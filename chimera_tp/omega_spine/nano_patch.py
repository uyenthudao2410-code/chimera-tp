"""Translate exact, digest-pinned Nano locations to the existing anchor gate."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import shutil
import sys


def _python(source, symbol, section):
    import ast

    tree = ast.parse(source)
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    body = tree.body
    parts = symbol.split(".")
    for i, part in enumerate(parts):
        matches = [node for node in body if isinstance(node, kinds) and node.name == part]
        if len(matches) != 1:
            raise ValueError("ambiguous or missing declaration")
        selected = matches[0]
        if i < len(parts) - 1 and not isinstance(selected, ast.ClassDef):
            raise ValueError("expected class")
        body = selected.body
    target = selected
    if section is not None:
        matches = [item for item in ast.walk(selected)
                   if isinstance(item, ast.stmt) and item is not selected and item.lineno == section]
        if len(matches) != 1:
            raise ValueError("missing whole statement")
        target = matches[0]
    decorators = getattr(target, "decorator_list", [])
    first = decorators[0].lineno if decorators else target.lineno
    last = target.end_lineno
    lines = source.split("\n")
    if lines[first - 1].encode()[:target.col_offset].strip() or lines[last - 1].encode()[target.end_col_offset:].strip():
        raise ValueError("shared line")
    return [first, last, type(selected).__name__, type(target).__name__]


def _payload(data, suffix, symbol, section):
    """Send a JSON string to either parser without decoding the entire file here."""
    from .nano_projection import _source_bytes

    meta = json.dumps(dict(format=suffix[1:], symbol=symbol, section=section), ensure_ascii=False)
    out = io.BytesIO()
    out.write(meta[:-1].encode())
    out.write(b', "source": "')
    with io.TextIOWrapper(io.BytesIO(_source_bytes(data)), encoding="utf-8", newline="") as src:
        while text := src.read(32768):
            out.write(json.dumps(text, ensure_ascii=False)[1:-1].encode())
    out.write(b'"}')
    return out.getvalue()


def _locate(data, suffix, symbol, section):
    from .nano_projection import _adapter, _JS, _MAX_SOURCE, _worker

    if not data or len(data) > _MAX_SOURCE:
        raise ValueError("source missing or too large")
    if suffix == ".py" and not getattr(sys, "frozen", False):
        command = [sys.executable, "-I", "-X", "utf8", __file__]
    elif suffix in _JS:
        adapter, node = _adapter(), shutil.which("node")
        if not adapter or not node or not adapter.with_name("patch.mjs").is_file():
            raise ValueError("patch adapter unavailable")
        command = [node, "--max-old-space-size=192", str(adapter.with_name("patch.mjs"))]
    else:
        raise ValueError("unsupported Nano target")
    return _worker(command, _payload(data, suffix, symbol, section), 8)


def anchor(edit, data, target: Path, relative, line_anchor):
    from .nano_projection import project_file

    symbol = edit.get("symbol")
    section = edit.get("section")
    new = edit.get("new")
    if (set(edit) - {"path", "symbol", "sha256", "new", "section"}
            or not isinstance(symbol, str) or not symbol.strip() or len(symbol) > 128
            or "section" in edit and (type(section) is not int or section < 1)
            or not isinstance(new, str) or not new.strip() or "\ufeff" in new
            or not isinstance(edit.get("sha256"), str) or len(edit["sha256"]) != 64):
        raise ValueError("expected exact symbol, sha256, replacement and optional landmark line")
    if data is None or hashlib.sha256(data).hexdigest() != edit["sha256"]:
        raise ValueError("anchor_stale")
    # Resolve against the original bytes first. Refuse approximate matches,
    # truncated 60-line sections, route strings, aliases and shared lines.
    first, last, *kind = _locate(data, target.suffix.lower(), symbol, section)
    info = project_file(target, focus=symbol, expected=edit["sha256"], section=section, limit=256)
    if (info.get("symbol") != symbol or [info.get("start_line"), info.get("end_line")] != [first, last]):
        raise ValueError("not a unique complete zoom range")
    if section is not None:
        from .nano_projection import _index, _source_bytes
        index, _ = _index(_source_bytes(data), target.suffix.lower(), edit["sha256"])
        if not any(a == first and b == last for a, b, _ in index["points"]):
            raise ValueError("expected a complete landmark")
    lines = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n")
    if first == 1 and data.startswith(b"\xef\xbb\xbf"):
        new = "\ufeff" + new
    normalized = new.replace("\r\n", "\n").replace("\r", "\n").removesuffix("\n")
    replacement_lines = normalized.count("\n") + 1
    bounded = dict(path=edit["path"], new=new, base_sha256=edit["sha256"],
                   anchor_start=line_anchor(first, lines[first - 1].decode()),
                   anchor_end=line_anchor(last, lines[last - 1].decode()))
    record = dict(path=relative, symbol=symbol, lines=[first, last], replacement_lines=replacement_lines,
                  removed=last - first + 1, added=replacement_lines)
    if section is not None:
        record["section"] = section
    return bounded, record, kind


def validate_staged(target, data, records):
    shift = 0
    for item, kind in sorted(records, key=lambda row: row[0]["lines"][0]):
        expected = item["lines"][0] + shift
        span = _locate(data, target.suffix.lower(), item["symbol"], expected if "section" in item else None)
        if span != [expected, expected + item["replacement_lines"] - 1, *kind]:
            raise ValueError("replacement must preserve named declaration or complete statement")
        shift += item["added"] - item["removed"]


if __name__ == "__main__":
    request = json.load(sys.stdin)
    print(json.dumps(_python(request["source"], request["symbol"], request["section"])))
