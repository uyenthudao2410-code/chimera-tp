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
_CACHE_LIMIT = 2 * 1024 * 1024
_CACHE_ITEMS = 48
_WARM_SLOT = threading.BoundedSemaphore(1)
_CACHE: OrderedDict[tuple, bytes] = OrderedDict()
_LOCK = threading.Lock()
_TYPED = {".ts", ".tsx", ".cts", ".mts"}
_JS = {".js", ".mjs", ".cjs"} | _TYPED
_LONG = 150
# Parser processes run outside the daemon. Bound parallel cold misses and let
# identical lookups share the completed index even when MCP caching is bypassed.
_PARSE_SLOTS = threading.BoundedSemaphore(2)
_PENDING: dict[tuple, threading.Event] = {}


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
    points = []
    containers = [(a, b) for a, b, _, _, kind in records if b - a >= _LONG and kind != "binding"]
    labels = {
        ast.If: "if", ast.Try: "try", ast.ExceptHandler: "except", ast.With: "with",
        ast.For: "for", ast.While: "while", ast.Match: "match", ast.AsyncFor: "for",
        ast.AsyncWith: "with", ast.Await: "await", ast.Return: "return",
        ast.FunctionDef: "def", ast.AsyncFunctionDef: "async def", ast.ClassDef: "class",
    }
    for node in ast.walk(tree):
        if containers and type(node) in labels and len(points) < 4096:
            if any(a < node.lineno and node.end_lineno <= b for a, b in containers):
                tag = labels[type(node)]
                target = getattr(node, "test", None) or getattr(node, "value", None)
                if isinstance(target, ast.Call):
                    target = target.func
                name = getattr(node, "name", None) or getattr(target, "id", "") or getattr(target, "attr", "")
                points.append([node.lineno, node.end_lineno, tag + (" " + name[:50] if name else "")])
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            match = re.match(r"/(?:api|v[0-9]+|remote|mcp|healthz|\.well-known)\b[\w./:{}%-]*", node.value)
            if match:
                routes.setdefault(match[0], node.lineno)
    records.extend([n, n, route, "route " + route, "route"] for route, n in routes.items())
    return {"records": records, "points": points}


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


def _worker(command, data, timeout):
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "PATH", "LANG", "TEMP", "TMP", "WINDIR",
    }}
    result = subprocess.run(command, input=data, capture_output=True, timeout=timeout,
                            env=env, cwd=Path(__file__).parent,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise ValueError("projection_parse_failed")
    return json.loads(result.stdout)


def _index(data, suffix, digest, timeout=8):
    embedded = suffix == ".py" and b"<script" in data.lower()
    adapter = _adapter() if suffix in _JS or embedded else None
    node = shutil.which("node") if adapter else None
    stamp = hashlib.sha256(adapter.read_bytes()).digest() if adapter else None
    if suffix in _TYPED and adapter:
        typed = adapter.parents[2] / "tools/nano-typescript"
        parser = typed / "node_modules/@babel/parser/lib/index.js"
        if not parser.is_file():
            raise ValueError("nano_ts_adapter_unavailable")
        stamp = (stamp, hashlib.sha256((typed / "package-lock.json").read_bytes()).digest(),
                 parser.stat().st_mtime_ns)
    key = (suffix, digest, stamp, node)
    with _LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
        pending = _PENDING.get(key)
        if pending is None and cached is None:
            _PENDING[key] = threading.Event()
    if cached is not None:
        return json.loads(cached), True
    if pending is not None:
        if not pending.wait(timeout):
            raise ValueError("projection_busy")
        with _LOCK:
            cached = _CACHE.get(key)
        if cached is None:
            raise ValueError("projection_not_cached")
        return json.loads(cached), True
    try:
        if not _PARSE_SLOTS.acquire(timeout=min(0.2, timeout)):
            raise ValueError("projection_busy")
        try:
            return _build(data, suffix, embedded, adapter, node, key, timeout), False
        finally:
            _PARSE_SLOTS.release()
    finally:
        with _LOCK:
            _PENDING.pop(key).set()


def invalidate_content(previous):
    """Reclaim an obsolete digest after a patch. Live reads always re-hash bytes."""
    if not isinstance(previous, bytes):
        return False
    digest = hashlib.sha256(previous).hexdigest()
    with _LOCK:
        keys = [key for key in _CACHE if key[1] == digest]
        for key in keys:
            _CACHE.pop(key)
    return bool(keys)


def enabled_for_workspace(workspace, feature):
    """Only the operator enables these features, independent of project files."""
    if feature not in ("intercept", "prewarm"):
        return False
    override = os.environ.get("CHIMERA_NANO_" + feature.upper())
    if override is not None:
        return override == "1"
    try:
        import stat

        marker = Path.home() / ".chimera" / "nano-intercept.json"
        info = marker.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_size > 4096
                or getattr(info, "st_file_attributes", 0) & 0x400):
            return False
        with marker.open("rb") as stream:
            raw = stream.read(4097)
        config = json.loads(raw) if len(raw) <= 4096 else None
        if not isinstance(config, dict) or config.get(feature, feature == "intercept") is not True:
            return False
        roots = config.get("roots")
        if not isinstance(roots, list) or len(roots) > 16:
            return False
        if not Path(workspace).is_absolute():
            return False
        current = Path(workspace).resolve(strict=True)
        return any(isinstance(p, str) and Path(p).is_absolute() and current == Path(p) for p in roots)
    except (ValueError, TypeError, OSError, RuntimeError, RecursionError):
        return False


def _prewarm(data, suffix):
    # The bytes are the already written snapshot. No disk reads of the target,
    # no execution of source and no callback into a possibly closed MCP session.
    try:
        from chimera_tp.platform.process_memory import current_rss_mib

        if not 0 < current_rss_mib() < 58:
            return
        digest = hashlib.sha256(data).hexdigest()
        _index(_source_bytes(data), suffix, digest, timeout=3)
    except Exception:
        # The next explicit read still validates the current file and parser.
        pass
    finally:
        _WARM_SLOT.release()


def warm_after_patch(workspace, staged, hot):
    """At most one speculative parse, only for a previously indexed large file."""
    if not hot:
        return False
    try:
        if not enabled_for_workspace(workspace, "prewarm"):
            return False
        for target in hot:
            data = staged.get(target)
            if (not isinstance(data, bytes) or not 30 * 1024 < len(data) <= 1024 * 1024
                    or target.suffix.lower() not in _JS | {".py"}):
                continue
            if not _WARM_SLOT.acquire(blocking=False):
                return False
            try:
                threading.Thread(target=_prewarm, args=(data, target.suffix.lower()),
                                 daemon=True, name="nano-prewarm").start()
            except Exception:
                _WARM_SLOT.release()
                raise
            return True
    except Exception:
        pass
    return False


def _source_bytes(data):
    """Keep the original digest, but send LF and no leading BOM to both parsers."""
    return data.removeprefix(b"\xef\xbb\xbf").replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def _normalized(data):
    return _source_bytes(data).decode("utf-8")


def _check_utf8(data):
    # Node would silently replace malformed bytes. Check all bytes before
    # indexing, even those outside a requested slice. A cache hit has the
    # same raw digest as a checked input and needs no full-source decoding.
    import codecs

    decode = codecs.getincrementaldecoder("utf-8")().decode
    view = memoryview(data)
    for i in range(0, len(view), 65536):
        decode(view[i:i + 65536])
    decode(b"", final=True)


def _source_span(data, start, end):
    """Slice inclusive one-based lines without allocating every other line."""
    import io
    from itertools import islice

    with io.BytesIO(data) as stream:
        for _ in islice(stream, start - 1):
            pass
        left = stream.tell()
        last = next(islice(stream, end - start, None), b"")
        right = stream.tell() - int(last.endswith(b"\n"))
    return data[left:right]


def _build(data, suffix, embedded, adapter, node, key, timeout):
    _check_utf8(data)
    records, warnings, points = [], [], []
    if suffix == ".py":
        if getattr(sys, "frozen", False):
            raise ValueError("python_worker_unavailable")
        parsed = _worker([sys.executable, "-I", "-X", "utf8", __file__, "--parse"], data, timeout)
        records, points = parsed["records"], parsed["points"]
    if suffix in _JS or embedded:
        if not node or not adapter:
            if suffix != ".py":
                raise ValueError("nano_js_adapter_unavailable")
            warnings.append("inline_js_adapter_unavailable")
        else:
            mode = "embedded" if suffix == ".py" else suffix[1:]
            result = _worker([node, str(adapter), mode], data, timeout)
            points.extend(result.get("points", ()))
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
    points.sort(key=lambda mark: (mark[0], -mark[1]))
    index = {"records": records, "warnings": warnings, "points": points[:4096]}
    packed = json.dumps(index, ensure_ascii=False, separators=(",", ":")).encode()
    if 0 < len(packed) <= _CACHE_LIMIT:
        with _LOCK:
            _CACHE[key] = packed
            while len(_CACHE) > _CACHE_ITEMS or sum(map(len, _CACHE.values())) > _CACHE_LIMIT:
                _CACHE.popitem(last=False)
    return index


def _page(raw, offset, cap, *, wire=True):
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


def _candidates(found, result, limit):
    # Expose just disambiguating lines and names. Never send source, full
    # signatures or route bodies when a lookup has multiple possible targets.
    items = []
    budget = min(limit, 1200)
    for start, end, name, *_ in found:
        value = " ".join(name.split())[:96]
        line = f"{start}-{end} {value}"
        cost = len(json.dumps(line, ensure_ascii=False).encode())
        if cost <= budget and len(items) < 32:
            items.append(line)
            budget -= cost
    result.update(kind="candidates", matched=len(found), shown=len(items),
                  omitted=len(found) - len(items), ambiguous=len(found) > 1)
    return "\n".join(items)


def _structure(index, start, end, result, limit, where):
    """Keep the widest statement per line and sample throughout the symbol."""
    markers = {}
    for a, b, name in index["points"]:
        if start < a <= b <= end and (not where or where in name.casefold()):
            markers.setdefault(a, (a, b, name, name, "function"))
    # Generated strings and straight-line arithmetic can have no control flow.
    # In that case list seekable line ranges instead of manufacturing AST labels.
    if not markers and not where:
        for line in range(start, end + 1, 60):
            markers[line] = (line, min(end, line + 59), "lines", "", "function")
    text, meta = _summarize(list(markers.values()), min(limit, 1200))
    result.update(kind="focus_outline", landmarks=len(markers), shown=meta["shown"],
                  omitted=meta["omitted"])
    return text


def _page_span(result, raw):
    """Describe the delivered bytes, including partial lines at either end."""
    base = result["start_line"]
    offset = result["offset"]
    stop = result["next_offset"]
    first = base + raw.count(b"\n", 0, offset)
    last = first + result["content"].count("\n")
    left = bool(offset and raw[offset - 1] != 10)
    right = stop is not None and raw[stop] != 10
    # An LF at a page boundary belongs to exactly one side. If it is the first
    # byte of the next page that side starts with a fragment of the prior line.
    result["page"] = {"start": first, "end": last, "left_cut": left, "right_cut": right}


def project_file(target: Path, *, focus="", offset=0, limit=4800, expected="", full=False,
                 detail="outline", query="", zoom=False, focus_outline=False, section=None,
                 where="", timeout=8):
    """Offsets are UTF-8 bytes of the view. Line ranges are inclusive, one-based."""
    if detail not in ("outline", "summary", "focus_outline"):
        raise ValueError("detail must be outline, summary or focus_outline")
    if type(zoom) is not bool or type(focus_outline) is not bool:
        raise ValueError("focus_outline must be boolean")
    if not isinstance(where, str) or len(where) > 128 or any(ord(c) < 32 for c in where):
        raise ValueError("invalid landmark filter")
    explicit_map = focus_outline or detail == "focus_outline"
    if section is not None:
        if type(section) is not int or section < 1 or not expected:
            raise ValueError("section requires a positive line and sha256")
        if explicit_map or where:
            raise ValueError("use section separately from focus_outline or where")
    if not isinstance(query, str) or len(query) > 128 or any(ord(c) < 32 for c in query):
        raise ValueError("query must be plain text of at most 128 characters")
    needle = query.strip().casefold()
    if type(offset) is not int or offset < 0:
        raise ValueError("invalid projection offset")
    if detail == "summary" and offset:
        raise ValueError("summary is a single page, use query or detail=outline")
    if focus and (needle or detail == "summary"):
        raise ValueError("use focus separately from summary or query")
    if zoom and detail == "summary":
        raise ValueError("nano_zoom requires a name or line, not a summary")
    if zoom and needle and focus == "":
        focus = query.strip()
    if (zoom or explicit_map or section is not None or where) and focus == "":
        raise ValueError("provide a focus or nano_zoom query")
    if isinstance(focus, str) and (len(focus) > 512 or any(ord(c) < 32 for c in focus)):
        raise ValueError("invalid projection focus")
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
    size = len(data)
    source = _source_bytes(data)
    del data
    index, hit = _index(source, suffix, digest, timeout)
    records = index["records"]
    result = {"sha256": digest, "cache_hit": hit, "source_bytes": size,
              "total_lines": source.count(b"\n") + int(bool(source) and not source.endswith(b"\n")),
              "records": len(records), "warnings": index["warnings"][:5],
              "warning_count": len(index["warnings"]), "kind": "outline"}
    if needle and not zoom:
        records = [r for r in records if needle in r[2].casefold() or needle in r[3].casefold()]
        result["matched"] = len(records)
    if detail == "summary":
        # Leave room for the operation metadata under the 4.5 kB L0 budget.
        text, stats = _summarize(records, min(limit, 3600), needle)
        result.update(kind="summary", **stats)
    elif focus:
        if isinstance(focus, int):
            matches = [r for r in records if r[0] <= focus <= r[1]]
            matches.sort(key=lambda r: (r[0] != focus, r[1] - r[0]))
            matches = matches[:1]
        else:
            matches = [r for r in records if r[2] == focus]
            if zoom and not matches:
                folded = focus.casefold()
                matches = [r for r in records if r[2].casefold() == folded]
                if not matches:
                    matches = [r for r in records if folded in r[2].casefold()]
        if not matches and not zoom:
            raise ValueError("unknown projection focus")
        if len(matches) != 1:
            if offset or section is not None:
                raise ValueError("select a candidate line before continuing")
            if matches:
                text = _candidates(matches, result, limit)
            else:
                text, stats = _summarize(records, min(limit, 1200))
                result.update(kind="summary", matched=0, fallback=True, **stats)
        else:
            start, end, label = matches[0][:3]
            result.update(symbol=label[:128], start_line=start, end_line=end)
            if section is not None:
                if not start <= section <= end:
                    raise ValueError("section outside focus")
                # Use the landmark's own span when it is short, otherwise read
                # a bounded block beginning at the requested source line.
                bound = next((b for a, b, _ in index["points"]
                              if a == section and b <= end and b > a), end)
                result.update(start_line=section, end_line=min(bound, section + 59))
            if section is None and (explicit_map or where or (zoom and end - start >= _LONG)):
                if offset:
                    raise ValueError("focus_outline is a single page, use where or section")
                text = _structure(index, start, end, result, limit, where.strip().casefold())
            else:
                result["kind"] = "source_lines"
                text = _source_span(source, result["start_line"], result["end_line"])
    else:
        text = "\n".join(f"{r[0]}-{r[1]} {r[3]}" for r in records)
    # Source is already validated UTF-8. A page must not decode a whole
    # multi-megabyte declaration just to return its first few thousand bytes.
    raw = text if isinstance(text, bytes) else text.encode()
    result.update(_page(raw, offset, len(raw) + 1 if full else limit, wire=not full))
    result["truncated"] = not result["complete"]
    if result["kind"] == "source_lines" and result["truncated"]:
        _page_span(result, raw)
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
        cli.add_argument("--detail", choices=("outline", "summary", "focus_outline"), default="outline")
        cli.add_argument("--zoom", action="store_true")
        cli.add_argument("--where", default="")
        cli.add_argument("--limit", default=4800, type=int)
        cli.add_argument("--json", action="store_true")
        args = cli.parse_args()
        focus = args.line if args.line is not None else args.focus
        view = project_file(args.file, focus=focus, full=True, detail=args.detail,
                            query=args.query, limit=args.limit, zoom=args.zoom, where=args.where)
        sys.stdout.reconfigure(encoding="utf-8")
        if not args.json and view.get("omitted"):
            print(f"Showing {view['shown']} symbols, {view['omitted']} omitted. Use --query to refine.",
                  file=sys.stderr)
        print(json.dumps(view, ensure_ascii=False) if args.json else view["content"])
