"""Read-only, paged source views. Parse large inputs outside the daemon."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from collections import OrderedDict

_MAX_SOURCE = 2_500_000
_CACHE_LIMIT = 512 * 1024
_CACHE: OrderedDict[tuple, bytes] = OrderedDict()
_LOCK = threading.Lock()
_JS = {".js", ".mjs", ".cjs"}


def _python(source):
    import ast
    import io
    import re
    import tokenize

    tree = ast.parse(source)
    lines = source.split("\n")
    records, routes = [], {}
    defs = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)

    def signature(node):
        start = node.lineno - 1
        first = lines[start].encode()[:node.col_offset].decode()
        header = "\n".join(lines[start:node.body[0].lineno])[len(first):]
        level = 0
        for t in tokenize.generate_tokens(io.StringIO(header).readline):
            if t.type != tokenize.OP:
                continue
            if t.string == ":" and not level:
                line, col = t.end
                return "\n".join(header.split("\n")[:line - 1] + [header.split("\n")[line - 1][:col]])
            level += int(t.string in "([{") - int(t.string in ")]}")
        raise ValueError("Python signature not resolved")

    def visit(body, prefix=""):
        for node in body:
            if isinstance(node, defs):
                label = prefix + node.name
                first = node.decorator_list[0].lineno if node.decorator_list else node.lineno
                header = signature(node).replace(node.name + "(", label + "(", 1) if prefix else signature(node)
                kind = "class" if isinstance(node, ast.ClassDef) else "function"
                records.append([first, node.end_lineno, label, header, kind])
                if isinstance(node, ast.ClassDef):
                    visit(node.body, label + ".")
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    for part in ast.walk(target):
                        if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store):
                            name = prefix + part.id
                            records.append([node.lineno, node.end_lineno, name, name + " = …", "binding"])
            elif isinstance(node, ast.If):
                visit(node.body, prefix)
                visit(node.orelse, prefix)

    visit(tree.body)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            match = re.match(r"/(?:api|v[0-9]+|remote|mcp|healthz|\.well-known)\b[\w./:{}%-]*", node.value)
            if match:
                routes.setdefault(match[0], node.lineno)
    records.extend([n, n, route, "route " + route, "route"] for route, n in routes.items())
    return records


def _adapter():
    try:
        config = Path.home() / ".chimera" / "nano-js.json"
        value = os.environ.get("CHIMERA_NANO_JS_ADAPTER") or json.loads(config.read_bytes())["adapter"]
        adapter = Path(value)
        if adapter.is_absolute() and adapter.is_file():
            entry = adapter.resolve().parent / "nano" / "project.mjs"
            if entry.is_file():
                return entry
    except (ValueError, OSError, KeyError, TypeError):
        pass
    return None


def _worker(command, data):
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "PATH", "LANG", "TEMP", "TMP", "WINDIR",
    }}
    result = subprocess.run(command, input=data, capture_output=True, timeout=8,
                            env=env, cwd=Path(__file__).parent,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise ValueError("projection_parse_failed")
    return json.loads(result.stdout)


def _index(data, suffix, digest):
    embedded = b"<script" in data.lower()
    adapter = _adapter() if suffix in _JS or embedded else None
    node = shutil.which("node") if adapter else None
    stamp = hashlib.sha256(adapter.read_bytes()).digest() if adapter else None
    key = (suffix, digest, stamp, node)
    with _LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
    if cached is not None:
        return json.loads(cached), True
    records, warnings = [], []
    if suffix == ".py":
        if getattr(sys, "frozen", False):
            raise ValueError("python_worker_unavailable")
        records = _worker([sys.executable, "-I", "-X", "utf8", __file__, "--parse"], data)
    if suffix in _JS or embedded:
        if not node or not adapter:
            if suffix != ".py":
                raise ValueError("nano_js_adapter_unavailable")
            warnings.append("inline_js_adapter_unavailable")
        else:
            mode = "embedded" if suffix == ".py" else suffix[1:]
            result = _worker([node, str(adapter), mode], data)
            for row in result["records"]:
                if len(row) == 4:  # Compatibility with the v4 JavaScript adapter.
                    header = row[3].split(" | ", 1)[-1]
                    tag = "function"
                    if header.startswith("route "):
                        tag = "route"
                    elif header.startswith("class "):
                        tag = "class"
                    elif header.startswith("export "):
                        tag = "export"
                    elif header.startswith(("const ", "let ", "var ")) and "=" not in header:
                        tag = "binding"
                    row.append(tag)
                records.append(row)
            warnings.extend(result["warnings"])
    if len(records) > 20_000:
        raise ValueError("too many projection records")
    records.sort(key=lambda rec: (rec[0], rec[1], rec[2]))
    for row in records:
        if row[2] not in row[3]:
            row[3] = row[2] + " | " + row[3]
    index = {"records": records, "warnings": warnings}
    packed = json.dumps(index, ensure_ascii=False, separators=(",", ":")).encode()
    if 0 < len(packed) <= _CACHE_LIMIT:
        with _LOCK:
            _CACHE[key] = packed
            while len(_CACHE) > 16 or sum(map(len, _CACHE.values())) > _CACHE_LIMIT:
                _CACHE.popitem(last=False)
    return index, False


def _page(text, offset, cap, *, wire=True):
    raw = text.encode()
    if type(offset) is not int or offset < 0 or offset > len(raw):
        raise ValueError("invalid projection offset")
    part = raw[offset:offset + cap]
    if len(raw) > offset + cap and b"\n" in part:
        part = part[:part.rindex(b"\n") + 1]
    while part:
        try:
            content = part.decode()
            break
        except UnicodeDecodeError as error:
            if error.start == 0:
                raise ValueError("invalid UTF-8 projection boundary") from None
            part = part[:error.start]
    else:
        content = ""
    # Quotes, backslashes and control characters can overflow the MCP wire
    # limit even when the raw UTF-8 page fits. Advance only by delivered bytes.
    if wire and len(json.dumps(content, ensure_ascii=False).encode()) > 6002:
        size = 0
        for i, char in enumerate(content):
            size += len(json.dumps(char, ensure_ascii=False).encode()) - 2
            if size > 6000:
                content = content[:i]
                break
    end = offset + len(content.encode())
    return {"content": content, "offset": offset, "view_bytes": len(raw),
            "next_offset": end if end < len(raw) else None, "complete": end == len(raw) and not offset}


def _summarize(records, budget, needle=""):
    """Return one page of whole names with source line numbers.

    Share the budget across classes, exports, routes and functions. Within
    each category sample endpoints and midpoints around the file. Searching
    always starts from the complete index, not the visible sample.
    """
    from collections import Counter, deque
    from itertools import zip_longest

    rows = [row for row in records if row[4] != "binding"]
    counts = Counter(r[4] for r in rows)
    groups = {name: [] for name in ("class", "export", "route", "function")}
    exact = []
    for i, (start, end, label, _, kind) in enumerate(rows):
        # Names can include computed property syntax, line breaks and escapes.
        value = " ".join(label.split())
        # Make the cost of opening a large container visible before focus.
        location = str(start) if start == end else f"{start}-{end}"
        line = f"{location} {value}"
        cost = len(json.dumps(line, ensure_ascii=False).encode())  # include separator \n
        bucket = exact if needle and label.casefold() == needle else groups[kind]
        bucket.append((i, line, cost))

    def spread(entries):
        if not entries:
            return
        yield entries[0]
        if len(entries) == 1:
            return
        yield entries[-1]
        spans = deque([(0, len(entries) - 1)])
        while spans:
            left, right = spans.popleft()
            if right - left > 1:
                mid = (left + right) // 2
                yield entries[mid]
                spans.extend(((left, mid), (mid, right)))

    selected = []

    def take(entries):
        nonlocal budget
        for entry in entries:
            if entry and entry[2] <= budget:
                selected.append(entry[:2])
                budget -= entry[2]

    take(exact)
    for batch in zip_longest(*(spread(entries) for entries in groups.values())):
        if budget < 4:
            break
        take(batch)
    return "\n".join(line for _, line in sorted(selected)), {
        "categories": dict(counts),
        "shown": len(selected),
        "omitted": len(rows) - len(selected),
        "bindings_skipped": len(records) - len(rows),
    }


def project_file(target: Path, *, focus="", offset=0, limit=4800, expected="", full=False,
                 detail="outline", query=""):
    """Offsets are UTF-8 bytes of the view. Line ranges are inclusive, one-based."""
    if detail not in ("outline", "summary"):
        raise ValueError("detail must be outline or summary")
    if not isinstance(query, str) or len(query) > 128 or any(ord(c) < 32 for c in query):
        raise ValueError("query must be plain text of at most 128 characters")
    needle = query.strip().casefold()
    if type(offset) is not int or offset < 0:
        raise ValueError("invalid projection offset")
    if detail == "summary" and offset:
        raise ValueError("summary is a single page, use query or detail=outline")
    if focus and (needle or detail == "summary"):
        raise ValueError("use focus separately from summary or query")
    suffix = target.suffix.lower()
    if suffix not in _JS | {".py"} or not target.is_file():
        raise ValueError("unsupported projection file")
    if type(limit) is not int or not 256 <= limit <= 6000:
        raise ValueError("projection page budget must be 256..6000")
    with target.open("rb") as stream:
        data = stream.read(_MAX_SOURCE + 1)
    if len(data) > _MAX_SOURCE:
        raise ValueError("projection file exceeds 2500000 bytes")
    digest = hashlib.sha256(data).hexdigest()
    if offset and not expected:
        raise ValueError("continuation requires sha256")
    if expected and expected != digest:
        raise ValueError("source changed")
    if isinstance(focus, bool) or not isinstance(focus, (str, int)) or isinstance(focus, int) and focus < 1:
        raise ValueError("focus must be a symbol or positive source line")
    source = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    index, hit = _index(source.encode(), suffix, digest)
    records = index["records"]
    result = {"sha256": digest, "cache_hit": hit, "source_bytes": len(data),
              "total_lines": source.count("\n") + int(not source.endswith("\n") and bool(source)),
              "records": len(records), "warnings": index["warnings"][:5],
              "warning_count": len(index["warnings"]), "kind": "outline"}
    if needle:
        records = [r for r in records if needle in r[2].casefold() or needle in r[3].casefold()]
        result["matched"] = len(records)
    if detail == "summary":
        # Leave room for the operation metadata under the 4.5 kB L0 budget.
        text, stats = _summarize(records, min(limit, 3600), needle)
        result.update(kind="summary", **stats)
    elif focus:
        matches = [r for r in records if r[2] == focus or
                   (isinstance(focus, int) and r[0] <= focus <= r[1])]
        if not matches:
            raise ValueError("unknown projection focus")
        if isinstance(focus, int):
            matches.sort(key=lambda r: r[1] - r[0])
        elif len(matches) != 1:
            raise ValueError("ambiguous projection focus, use a line number")
        start, end, label = matches[0][:3]
        text = "\n".join(source.split("\n")[start - 1:end])
        result.update(kind="source_lines", symbol=label, start_line=start, end_line=end)
    else:
        text = "\n".join(f"{r[0]}-{r[1]} {r[3]}" for r in records)
    result.update(_page(text, offset, len(text.encode()) + 1 if full else limit, wire=not full))
    result["truncated"] = not result["complete"]
    return result


if __name__ == "__main__":
    if sys.argv[1:] == ["--parse"]:
        print(json.dumps(_python(sys.stdin.buffer.read().decode("utf-8"))))
    else:
        import argparse

        cli = argparse.ArgumentParser(description=__doc__)
        cli.add_argument("file", type=Path)
        group = cli.add_mutually_exclusive_group()
        group.add_argument("--focus", default="")
        group.add_argument("--line", type=int)
        cli.add_argument("--query", default="")
        cli.add_argument("--detail", choices=["outline", "summary"], default="outline")
        cli.add_argument("--limit", default=4800, type=int)
        cli.add_argument("--json", action="store_true")
        args = cli.parse_args()
        focus = args.line if args.line is not None else args.focus
        view = project_file(args.file, focus=focus, full=True, detail=args.detail,
                            query=args.query, limit=args.limit)
        sys.stdout.reconfigure(encoding="utf-8")
        if not args.json and view.get("omitted"):
            print(f"Showing {view['shown']} symbols, {view['omitted']} omitted. Use --query to refine.",
                  file=sys.stderr)
        print(json.dumps(view, ensure_ascii=False) if args.json else view["content"])
