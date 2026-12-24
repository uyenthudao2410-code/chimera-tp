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
                records.append([first, node.end_lineno, label, header])
                if isinstance(node, ast.ClassDef):
                    visit(node.body, label + ".")
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    for part in ast.walk(target):
                        if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store):
                            name = prefix + part.id
                            records.append([node.lineno, node.end_lineno, name, name + " = …"])
            elif isinstance(node, ast.If):
                visit(node.body, prefix)
                visit(node.orelse, prefix)

    visit(tree.body)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            match = re.match(r"/(?:api|v[0-9]+|remote|mcp|healthz|\.well-known)\b[\w./:{}%-]*", node.value)
            if match:
                routes.setdefault(match[0], node.lineno)
    records.extend([n, n, route, "route " + route] for route, n in routes.items())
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
            records.extend(result["records"])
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


def project_file(target: Path, *, focus="", offset=0, limit=4800, expected="", full=False):
    """Offsets are UTF-8 bytes of the view. Line ranges are inclusive, one-based."""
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
    source = data.decode("utf-8-sig").replace("\r\n", "\n")
    index, hit = _index(source.encode(), suffix, digest)
    records = index["records"]
    if isinstance(focus, bool) or not isinstance(focus, (str, int)) or isinstance(focus, int) and focus < 1:
        raise ValueError("focus must be a symbol or positive source line")
    result = {"sha256": digest, "cache_hit": hit, "source_bytes": len(data),
              "total_lines": source.count("\n") + int(not source.endswith("\n") and bool(source)),
              "records": len(records), "warnings": index["warnings"][:5],
              "warning_count": len(index["warnings"]), "kind": "outline"}
    if focus:
        matches = [r for r in records if r[2] == focus or
                   (isinstance(focus, int) and r[0] <= focus <= r[1])]
        if not matches:
            raise ValueError("unknown projection focus")
        if isinstance(focus, int):
            matches.sort(key=lambda r: r[1] - r[0])
        elif len(matches) != 1:
            raise ValueError("ambiguous projection focus, use a line number")
        start, end, label, _ = matches[0]
        text = "\n".join(source.split("\n")[start - 1:end])
        result.update(kind="source_lines", symbol=label, start_line=start, end_line=end)
    else:
        text = "\n".join(f"{a}-{b} {header}" for a, b, _, header in records)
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
        cli.add_argument("--json", action="store_true")
        args = cli.parse_args()
        focus = args.line if args.line is not None else args.focus
        view = project_file(args.file, focus=focus, full=True)
        sys.stdout.reconfigure(encoding="utf-8")
        print(json.dumps(view, ensure_ascii=False) if args.json else view["content"])
