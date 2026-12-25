"""A short-lived, compile-only Python process for bursts of large edits.

No project imports or code execution. Only one request may own a pipe at
once. Workers retire on inactivity, after a bounded batch or after a large
allocation. A transport failure never counts as successful verification.
"""
from __future__ import annotations

import json
import sys
import time


def check_source(source: str, path: str) -> dict:
    try:
        # For a UTF-8 signature let CPython validate the encoding cookie and
        # reject a second BOM. A decoded U+FEFF is otherwise illegal at column 1.
        code = source.encode("utf-8") if source.startswith("\ufeff") else source
        compile(code, path or "<memory>", "exec", dont_inherit=True)
        return {"ok": True, "diagnostics": [], "lang": "python"}
    except (SyntaxError, RecursionError, ValueError, OverflowError) as exc:
        diag = dict(file=path, line=getattr(exc, "lineno", None) or 1,
                    col=getattr(exc, "offset", None) or 0, severity="error",
                    code="PY_SYNTAX", message=str(getattr(exc, "msg", "") or exc)[:1800])
        return dict(ok=False, lang="python", diagnostics=[diag], errors=[diag],
                    warnings=[], error_count=1, warning_count=0)


def _statement_definitions(tree) -> int:
    """Only statement suites can contain def, async def or class statements."""
    import ast

    definitions = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    count = 0
    queue = [tree.body]
    while queue:
        for node in queue.pop():
            if isinstance(node, definitions):
                count += 1
            body = getattr(node, "body", None)
            if body:
                queue.append(body)
            other = getattr(node, "orelse", None)
            if other:
                queue.append(other)
            if isinstance(node, (ast.Try, ast.TryStar)):
                queue.extend(handler.body for handler in node.handlers)
                if node.finalbody:
                    queue.append(node.finalbody)
            elif isinstance(node, ast.Match):
                queue.extend(case.body for case in node.cases)
    return count


def _count_definitions(payload: list[str]) -> dict:
    """Parse data only. Isolate the AST allocator and failures from the daemon."""
    import ast
    import base64
    import warnings

    if not 1 <= len(payload) <= 256 or sum(map(len, payload)) > 512 * 1024:
        return {"ok": False, "error": "facts_packet_too_large"}
    counts = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for encoded in payload:
            blob = base64.b64decode(encoded, validate=True)
            try:
                tree = ast.parse(blob)
            except (SyntaxError, ValueError, UnicodeError):
                counts.append(-1)
            else:
                counts.append(_statement_definitions(tree))
                del tree
    return {"ok": True, "counts": counts}


def _serve() -> None:
    # The program runs by absolute filename under -I -S. Import only
    # the sibling stdlib memory reader, without loading the application.
    import os
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))
    from process_memory import memory_sample

    for frame in sys.stdin.buffer:
        start = time.perf_counter()
        cpu = time.process_time()
        serial, path, source = json.loads(frame)
        if isinstance(source, list) and path == "<source-facts>":
            # Each AST is an acyclic tree released before the next file.
            # Suspend cyclic GC only inside this bounded, isolated worker.
            import gc
            active = gc.isenabled()
            try:
                gc.disable()
                result = _count_definitions(source)
            finally:
                if active:
                    gc.enable()
        else:
            result = check_source(source, path)
        del frame, source
        rss, peak, private = memory_sample()
        result["worker"] = dict(
            pid=os.getpid(), serial=serial, peak_rss_mib=peak,
            private_mib=private, rss_mib=rss,
            cpu_ms=round((time.process_time() - cpu) * 1000, 3),
            work_ms=round((time.perf_counter() - start) * 1000, 3),
        )
        sys.stdout.buffer.write(json.dumps(result).encode("ascii") + b"\n")
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    _serve()
    raise SystemExit(0)


# Parent only. Keep these imports off the worker startup path.
if __name__ != "__main__":
    import atexit
    import os
    import subprocess
    import threading
    from pathlib import Path


class SyntaxWorker:
    """One lazy subprocess, owned by this interpreter, never shared over fork."""

    def __init__(self, *, idle_s: float = 3.0, max_jobs: int = 16,
                 timeout_s: float = 45, retire_mib: float = 64):
        self.idle_s = idle_s
        self.max_jobs = max_jobs
        self.timeout_s = timeout_s
        self.retire_mib = retire_mib
        self._lock = threading.Lock()
        self._proc = None
        self._idle = None
        self._serial = 0
        self._owner = os.getpid()

    def _discard(self):
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if self._owner == os.getpid() and proc.poll() is None:
                proc.kill()
            if self._owner == os.getpid():
                proc.wait(timeout=2)
        finally:
            for stream in (proc.stdin, proc.stdout):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass  # A dead worker may have left an unflushed pipe.

    def _expire(self, proc, serial):
        with self._lock:
            if self._proc is proc and self._serial == serial:
                self._discard()

    def close(self):
        with self._lock:
            self._discard()

    def _open(self):
        self._serial = 0
        self._owner = os.getpid()
        return subprocess.Popen(
            [sys.executable, "-I", "-S", "-B", "-u", str(Path(__file__).resolve())],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def request(self, source: str | list[str], path: str) -> dict:
        start = time.perf_counter()
        with self._lock:
            if self._owner != os.getpid() or self._proc is None or self._proc.poll() is not None:
                self._discard()
                self._proc = self._open()
            proc = self._proc
            if self._idle is not None:
                self._idle.cancel()
                self._idle = None
            self._serial += 1
            serial = self._serial
            timed_out = threading.Event()

            def interrupt():
                timed_out.set()
                try:
                    proc.kill()
                except OSError:
                    pass

            deadline = threading.Timer(self.timeout_s, interrupt)
            deadline.daemon = True
            deadline.start()
            try:
                try:
                    packet = json.dumps([serial, path, source], ensure_ascii=False).encode("utf-8")
                    proc.stdin.write(packet + b"\n")
                    proc.stdin.flush()
                    line = proc.stdout.readline(128 * 1024)
                finally:
                    deadline.cancel()
                    deadline.join()
                if timed_out.is_set():
                    raise subprocess.TimeoutExpired("syntax_worker", self.timeout_s)
                response = json.loads(line)
                if not isinstance(response, dict) or type(response.get("ok")) is not bool:
                    raise ValueError("invalid syntax response")
                stats = response.get("worker")
                if (not isinstance(stats, dict) or stats.get("serial") != serial
                        or stats.get("pid") != proc.pid):
                    raise ValueError("mismatched syntax response")
                stats["reused"] = serial > 1
                response["isolated"] = True
                if serial >= self.max_jobs or not 0 < stats["rss_mib"] < self.retire_mib:
                    self._discard()
                else:
                    self._idle = threading.Timer(self.idle_s, self._expire, (proc, serial))
                    self._idle.daemon = True
                    self._idle.start()
                response["elapsed_ms"] = round((time.perf_counter() - start) * 1000, 3)
                return response
            except BaseException:
                self._discard()
                raise


_worker = SyntaxWorker()


def _after_fork():
    global _worker
    _worker = SyntaxWorker()


def shutdown() -> None:
    _worker.close()


def release_compiler() -> None:
    """Reap an idle compiler before allocating a separate contract process."""
    if sys.platform.startswith("linux"):
        from .peer_guard import slot_resource
        with slot_resource(SyntaxWorker) as compiler:
            if compiler is not None:
                compiler.close()
                return
    shutdown()


def definition_counts(sources: list[str]) -> list[int]:
    """Count a bounded batch of base64-encoded Python files on the syntax pipe."""
    if sys.platform.startswith("linux"):
        from .peer_guard import slot_resource
        with slot_resource(SyntaxWorker) as compiler:
            reply = (compiler or _worker).request(sources, "<source-facts>")
    else:
        reply = _worker.request(sources, "<source-facts>")
    counts = reply.get("counts")
    if (not reply.get("ok") or not isinstance(counts, list) or len(counts) != len(sources)
            or any(type(n) is not int or n < -1 for n in counts)):
        raise ValueError("invalid definition counts")
    return counts


def large_syntax(source: str, path: str) -> dict:
    if sys.platform.startswith("linux"):
        from .peer_guard import slot_resource
        with slot_resource(SyntaxWorker) as compiler:
            if compiler is not None:
                return compiler.request(source, path)
    return _worker.request(source, path)


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)
atexit.register(shutdown)
