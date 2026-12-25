"""Local, bounded test/diff receipts. No shell, Git invocation or raw-output cache."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import threading

_MAX_BYTES = 4 * 1024 * 1024
_PACKET = 1500
# Large reports are handled one at a time. Diff parsing runs in a disposable
# interpreter, keeping its syntax trees and decoded hunks out of the daemon.
_SLOT = threading.BoundedSemaphore(1)
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
_FAILURE = re.compile(
    r"^(?:✖|× |not ok\b|FAIL(?:ED|URES?)?\b|ERROR\b|E\s{2,}\S|[A-Za-z.]*Error(?:\s|\[|:)|"
    r"Unhandled exception|Build FAILED|Traceback \(most recent call last\)|"
    r"(?:#|ℹ)?\s*fail(?:ed)?\s*:?\s*[1-9]\d*\b|[1-9]\d* (?:failed|errors?)\b)"
    r"|:\s+(?:fatal )?error (?:[A-Z]+\d+|[A-Z]+:)|(?:^|,\s+|^=+\s+)[1-9]\d* (?:failed|errors?)\b", re.I)
_PASS = re.compile(r"^(?:✔|✓|ok\s+\d+\b|PASS(?:ED)?\s+)", re.I)
_CASE = re.compile(
    r"^(?:FAILED\s+\S+::|ERROR\s+\S+::|✖\s+|not ok \d+|Failed\s+[\w.]+\s+\[|"
    r"_+ (?:ERROR (?:at (?:setup|teardown) of )?)?\S*test_\S+.* _+$)")
_EXPECT = re.compile(r"^(?:(?:E\s+)?(?:expected|actual)\s*[:=]|[+-](?:\s|$)|> +assert\b)", re.I)
_FRAME = re.compile(r'^(?:at\s+.+|File ".+?", line \d+|[^\s]+\.py:\d+[:\s]|.+\.cs:line \d+)')
_SUMMARY = re.compile(r"^(?:[ℹ#]\s*(?:tests?|pass|fail|skipped)\s+\d+\b|"
                      r"(?:=+\s*)?\d+\s+(?:failed|passed|error|skipped)|Passed!|Failed!)", re.I)


def _size(data):
    return len(json.dumps(data).encode())


def _clip(value, budget):
    # Account for quotes, control sequences and JSON ASCII escapes, including
    # surrogate pairs. Never expose a prefix as a complete line.
    if _size(value) <= budget:
        return value
    a, b = 0, len(value)
    while a < b:
        i = (a + b + 1) // 2
        if _size(value[:i] + "…") <= budget:
            a = i
        else:
            b = i - 1
    return value[:a] + "…"


def _log_lines(stream):
    """Keep the same first 2,048 characters and count every physical line once."""
    while head := stream.readline(2048):
        yield head
        # TextIOWrapper folds CRLF/CR to LF and checks UTF-8 even in the
        # discarded tail. A single long message must not allocate the log.
        if not head.endswith("\n"):
            while tail := stream.readline(16384):
                if tail.endswith("\n"):
                    break


def _test(stream, result, exit_code):
    if exit_code is not None and (type(exit_code) is not int or not -(2**31) <= exit_code < 2**32):
        raise ValueError("exit_code must be an integer")
    rows = {"cases": [], "signals": [], "stack": [], "assertions": [], "summary": []}
    count, failure, recent = 0, False, -1000
    seen = set()
    for count, original in enumerate(stream, 1):
        line = _ANSI.sub("", original[:2048]).strip()
        if not line or _PASS.search(line):
            continue
        if _CASE.search(line):
            group = "cases"
            failure, recent = True, count
        elif _FRAME.search(line):
            group = "stack"
        elif _EXPECT.search(line) and (count - recent < 48 or exit_code):
            group = "assertions"
        elif _FAILURE.search(line) and not line.startswith(("(\"", "('", "'", '"')):
            group = "signals"
            failure, recent = True, count
        elif _SUMMARY.search(line):
            group = "summary"
        else:
            continue
        bucket = rows[group]
        if group == "signals" and _SUMMARY.search(line) and len(rows["summary"]) < 8:
            # Preserve a terminal pytest verdict even after repeated cascades.
            group, bucket = "summary", rows["summary"]
        if line not in seen and len(bucket) < (12 if group == "stack" else 20):
            seen.add(line)
            bucket.append(_clip(f"{count} {line}", 180 if group != "stack" else 100))
    status = ("conflict" if exit_code == 0 and failure else "failed" if failure or exit_code
              else "passed" if exit_code == 0 else "unknown")
    result.update(exit_code=exit_code, status=status, lines=count, omitted_lines=count)
    result.update({key: [] for key in rows})
    # Keep the first error AND assertion evidence before stack/context.
    for key, start, stop in (("cases", 0, 1), ("signals", 0, 1), ("assertions", 0, 2),
                             ("stack", 0, 1), ("summary", 0, 6), ("cases", 1, 3),
                             ("assertions", 2, 3), ("signals", 1, 4), ("stack", 1, 12),
                             ("signals", 4, 20), ("assertions", 3, 20)):
        for text in rows[key][start:stop]:
            result[key].append(text)
            if _size(result) > _PACKET:
                result[key].pop()
                break
            result["omitted_lines"] -= 1


def summarize_post_tool(text, raw_ref, exit_code, *, json_preview=None):
    """Bound a PostToolUse receipt for a result the caller has already captured.

    Do not spawn a syntax worker or retain another copy on the synchronous
    hook path. Diff line counts are previews only, never move certificates.
    """
    if (not raw_ref or not isinstance(raw_ref, str) or len(raw_ref) > 120 or
            not isinstance(text, str) or len(text) > 262144 or "\0" in text or
            type(exit_code) is not int or not -(2**31) <= exit_code < 2**32):
        return None
    if not _SLOT.acquire(blocking=False):
        return None
    try:
        size = len(text.encode("utf-8"))
        if not 8192 < size <= 262144:
            return None
        packet = dict(raw_ref=raw_ref, raw_bytes=size, exit_code=exit_code)
        head = text.lstrip()[:128]
        if head.startswith(("diff --git ", "--- ")):
            files = text.count("\ndiff --git ") + int(text.startswith("diff --git "))
            hunks = sum(1 for _ in re.finditer(r"(?m)^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@", text))
            if not hunks or exit_code not in (0, 1):
                return None
            packet.update(kind="diff", files=files or None, hunks=hunks, first=_clip(head.splitlines()[0], 180))
        elif head.startswith(("{", "[")):
            # Use the hook's existing JSON guard. Do not parse a huge array of
            # tiny objects or fall back to a plaintext preview on refusal.
            if not json_preview or size > 65536 or exit_code:
                return None
            view = json_preview(text)
            if not view:
                return None
            packet.update(kind="json", preview=_clip(view, 1050))
        else:
            packet.update(kind="test")
            _test(_log_lines(io.StringIO(text, newline=None)), packet, exit_code)
            if not (packet["cases"] or packet["signals"] or packet["summary"]):
                return None
            if exit_code and not (packet["cases"] or packet["signals"]):
                return None
        return packet if _size(packet) <= _PACKET else None
    except (ValueError, OverflowError, RecursionError):
        return None
    finally:
        _SLOT.release()


def summarize_verification(out, stdout, stderr):
    """Opt-in Iron Cage view. No new durable storage or replay capability."""
    if len(stdout) + len(stderr) > 1_048_576 or "\0" in stdout or "\0" in stderr:
        return
    if not _SLOT.acquire(blocking=False):
        return
    try:
        packet = dict(source="iron_cage", recall=False, verify_ok=out["ok"],
                      stdout_chars=len(stdout), stderr_chars=len(stderr))

        def lines():
            for channel in (stdout, stderr):
                start = 0
                while start < len(channel):
                    end = channel.find("\n", start)
                    if end < 0:
                        end = len(channel)
                    yield channel[start:min(end, start + 2048)]
                    start = end + 1

        _test(lines(), packet, out["exit_code"])
        if not out["ok"] and packet["status"] == "passed":
            packet["status"] = "conflict"
        if _size(packet) > _PACKET:
            return
        out["nano_test_zoom"] = packet
        # Never discard a gate diagnostic, an unexplained failure or output
        # of a non-test command. File-backed review supports exact recall.
        explained = packet["cases"] or packet["signals"] or packet["summary"]
        if (explained and packet["status"] in ("passed", "failed")
                and bool(out["ok"]) == (packet["status"] == "passed")
                and out.get("stdout") == stdout[-4000:] and out.get("stderr") == stderr[-2000:]
                and not out.get("timed_out") and not out.get("error")
                and len(stdout) + len(stderr) > 1500):
            out["stdout"] = out["stderr"] = ""
            out["output_summarized"] = True
    finally:
        _SLOT.release()


def _recall(stream, result, offset, expected):
    size = result["raw_bytes"]
    if type(offset) is not int or not 0 <= offset <= size or result["raw_ref"] != expected:
        raise ValueError("recall requires a valid offset and matching raw_ref")
    stream.seek(offset)
    raw = stream.read(_PACKET)
    try:
        text = raw.decode("utf8")
    except UnicodeDecodeError as exc:
        if exc.reason != "unexpected end of data" or offset + len(raw) == size:
            raise ValueError("invalid UTF-8 input or offset") from exc
        text = raw[:exc.start].decode("utf8")
    result.update(offset=offset, next_offset=size, content="")
    a, b = 0, len(text)
    while a < b:
        i = (a + b + 1) // 2
        if _size(dict(result, content=text[:i])) <= _PACKET:
            a = i
        else:
            b = i - 1
    result["content"] = text[:a]
    end = offset + len(result["content"].encode("utf8"))
    result["next_offset"] = end if end < size else None
    if _size(result) > _PACKET:
        result["content"] = text[:a - 1]
        result["next_offset"] = offset + len(result["content"].encode("utf8"))


def _diff(stream, result):
    if __package__:
        from .nano_projection import _worker, _adapter
    else:
        # A file launched with python -I has neither a package nor a script
        # directory on sys.path. Resolve the sibling next to this reader.
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        try:
            from nano_projection import _worker, _adapter
        finally:
            sys.path.pop(0)

    adapter = _adapter()
    module = Path(__file__).with_name("nano_diff.py")
    details = _worker([sys.executable, "-I", "-X", "utf8", str(module),
                       str(adapter or "")], stream.read(_MAX_BYTES + 1), 12)
    if details.get("error") == "invalid_unified_diff":
        raise ValueError(
            "nano_diff_zoom requires a complete UTF-8 unified diff. "
            "Save git diff --no-color --output=review.diff or use nano_zoom for source."
        )
    result.update(details)
    for key in ("paths", "moves", "exact_runs"):
        while result[key] and _size(result) > _PACKET:
            result[key].pop()
            result["omitted_" + key] += 1
    if _size(result) > _PACKET:
        raise ValueError("diff receipt too large")


def review(target, op, *, index=0, exit_code=None, offset=None, raw_ref=None):
    if op not in ("nano_test_zoom", "nano_diff_zoom"):
        raise ValueError("unknown review operation")
    if not _SLOT.acquire(timeout=0.25):
        raise ValueError("review busy")
    try:
        with Path(target).open("rb") as stream:
            digest = hashlib.sha256()
            total = 0
            while chunk := stream.read(65536):
                total += len(chunk)
                if total > _MAX_BYTES or b"\x00" in chunk:
                    raise ValueError("review requires a text file up to 4 MiB")
                digest.update(chunk)
            result = dict(index=index, op=op, ok=True, raw_bytes=total, raw_ref=digest.hexdigest())
            stream.seek(0)
            if offset is not None or raw_ref is not None:
                _recall(stream, result, offset, raw_ref)
            elif op == "nano_diff_zoom":
                _diff(stream, result)
            else:
                text = io.TextIOWrapper(stream, encoding="utf-8-sig")
                try:
                    _test(_log_lines(text), result, exit_code)
                finally:
                    text.detach()
            # Never certify a concurrently modified log or patch.
            stream.seek(0)
            if hashlib.file_digest(stream, "sha256").hexdigest() != result["raw_ref"]:
                raise ValueError("evidence changed, retry")
            return result
    finally:
        _SLOT.release()


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("kind", choices=("test", "diff"))
    cli.add_argument("file", type=Path)
    cli.add_argument("--exit-code", type=int)
    cli.add_argument("--raw-ref")
    cli.add_argument("--offset", type=int)
    args = cli.parse_args()
    try:
        result = review(args.file, "nano_" + args.kind + "_zoom", exit_code=args.exit_code,
                        raw_ref=args.raw_ref, offset=args.offset)
    except ValueError as exc:
        cli.error(str(exc))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
