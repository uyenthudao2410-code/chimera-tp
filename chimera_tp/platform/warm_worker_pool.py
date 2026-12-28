"""CHIMERA Persistent Sentinel Worker Pool (Breakthrough #2A).

Eliminates repeated Windows/POSIX interpreter cold-spawn latency (`node -e` / `python -c`)
by keeping at most 1 lazy-started, BELOW_NORMAL persistent worker per runtime (`node`, `python`),
strictly framed by per-call random 128-bit UUID sentinels.

Hard Guarantees:
  - 0 MiB startup RSS (workers spawn lazily on first eligible call, auto-reap after idle TTL).
  - Per-call `cwd` and `env_overrides` restored after every execution.
  - Auto-recycle on timeout, worker crash, framing mismatch, or 64-job ceiling.
  - Unsafe / async / process-spawning snippets transparently fall back to fresh subprocess.
"""

from __future__ import annotations

import atexit
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_BELOW_NORMAL = 0x00004000 if os.name == "nt" else 0
_SENTINEL_PREFIX = "__CHIMERA_WARM_RES__"
_MAX_CODE_CHARS = 65_536
_MAX_JOBS_PER_WORKER = 64
_IDLE_REAP_S = 120.0

# Conservative fallback patterns: scripts using async event loops, child spawns, ESM imports,
# raw stdin, or hard process termination bypass the warm pool and run in a fresh subprocess.
_NODE_FALLBACK_RE = re.compile(
    r"\b(?:setTimeout|setInterval|setImmediate|process\.stdin|process\.reallyExit|"
    r"child_process|worker_threads|cluster|http\.createServer|net\.createServer|"
    r"await\s+|import\s+[\w{*'\"]|Promise\b)\b"
)
_PY_FALLBACK_RE = re.compile(
    r"\b(?:os\._exit|os\.fork|os\.exec|subprocess|multiprocessing|threading\.Thread|"
    r"sys\.stdin|asyncio\.run|atexit\.register|signal\.signal)\b"
)
_PS_FALLBACK_RE = re.compile(
    r"(?i)(?:\b(?:exit|Start-Process|Stop-Process|Read-Host|Enter-PSSession|Start-Job|"
    r"Register-ObjectEvent|Invoke-Expression|iex)\b|\[Console\]::|\[Environment\]::Exit)"
)

_PS_WORKER_BOOTSTRAP = (
    "$ErrorActionPreference='Continue';"
    "[Console]::InputEncoding=[System.Text.UTF8Encoding]::new($false);"
    "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
    "$__S='__CHIMERA_WARM_RES__';$__ORIG=(Get-Location).Path;"
    "while($true){"
    "$__L=[Console]::In.ReadLine();if($null -eq $__L){break};"
    "$__L=$__L.Trim();if(-not $__L){continue};"
    "try{$__R=$__L|ConvertFrom-Json}catch{continue};"
    "$__ID=[string]$__R.id;$__CODE=[string]$__R.code;$__CWD=[string]$__R.cwd;"
    "$__PREV=(Get-Location).Path;$__SAVED=@{};$__ADDED=@();"
    "$__OUT='';$__ERR='';$__RC=0;"
    "try{"
    "if($__R.env){foreach($__P in $__R.env.PSObject.Properties){"
    "$__K=$__P.Name;$__V=[string]$__P.Value;"
    "if(Test-Path \"Env:$__K\"){$__SAVED[$__K]=(Get-Item \"Env:$__K\").Value}else{$__ADDED+=$__K};"
    "Set-Item \"Env:$__K\" $__V}};"
    "if($__CWD){Set-Location -LiteralPath $__CWD};"
    "$global:LASTEXITCODE=0;"
    "$__SB=[scriptblock]::Create($__CODE);"
    "$__RES=@(& $__SB 2>&1);"
    "$__OL=New-Object System.Collections.Generic.List[string];"
    "$__EL=New-Object System.Collections.Generic.List[string];"
    "foreach($__ITEM in $__RES){"
    "if($__ITEM -is [System.Management.Automation.ErrorRecord]){$__EL.Add($__ITEM.ToString())}else{$__OL.Add(($__ITEM|Out-String).TrimEnd(\"`r\",\"`n\"))}"
    "};"
    "$__OUT=($__OL -join \"`n\");if($__OUT){$__OUT+=\"`n\"};"
    "$__ERR=($__EL -join \"`n\");if($__ERR){$__ERR+=\"`n\"};"
    "if($global:LASTEXITCODE -is [int] -and $global:LASTEXITCODE -ne 0){$__RC=[int]$global:LASTEXITCODE}"
    "elseif($__EL.Count -gt 0 -and -not $__OL.Count){$__RC=1}"
    "}catch{$__ERR+=($_.Exception.Message+\"`n\");$__RC=1}"
    "finally{"
    "try{Set-Location -LiteralPath $__PREV}catch{try{Set-Location -LiteralPath $__ORIG}catch{}};"
    "foreach($__K in $__ADDED){Remove-Item \"Env:$__K\" -ErrorAction SilentlyContinue};"
    "foreach($__K in $__SAVED.Keys){Set-Item \"Env:$__K\" $__SAVED[$__K]}"
    "};"
    "$__PL=(@{id=$__ID;exit_code=$__RC;stdout=$__OUT;stderr=$__ERR}|ConvertTo-Json -Compress);"
    "[Console]::Out.WriteLine($__S+$__ID+' '+$__PL);[Console]::Out.Flush()"
    "}"
)

_PY_WORKER_BOOTSTRAP = r'''
import io, json, os, sys, traceback
from contextlib import redirect_stdout, redirect_stderr

_REAL_OUT = sys.stdout
_SENTINEL = "__CHIMERA_WARM_RES__"
_ORIG_CWD = os.getcwd()

for _line in sys.stdin:
    _line = _line.strip()
    if not _line:
        continue
    try:
        _req = json.loads(_line)
    except Exception:
        continue
    _rid = str(_req.get("id") or "")
    _code = str(_req.get("code") or "")
    _cwd = _req.get("cwd") or _ORIG_CWD
    _env_ov = _req.get("env") or {}
    _saved_env = {}
    _added_env = []
    _prev_cwd = os.getcwd()
    _out_buf = io.StringIO()
    _err_buf = io.StringIO()
    _rc = 0
    try:
        for _k, _v in _env_ov.items():
            if _k in os.environ:
                _saved_env[_k] = os.environ[_k]
            else:
                _added_env.append(_k)
            os.environ[_k] = str(_v)
        if _cwd:
            os.chdir(_cwd)
        _ns = {"__name__": "__main__"}
        with redirect_stdout(_out_buf), redirect_stderr(_err_buf):
            try:
                exec(compile(_code, "<chimera_warm_py>", "exec"), _ns, _ns)
            except SystemExit as _se:
                if _se.code is None:
                    _rc = 0
                elif isinstance(_se.code, int):
                    _rc = int(_se.code)
                else:
                    _err_buf.write(str(_se.code) + "\n")
                    _rc = 1
            except BaseException:
                traceback.print_exc(file=_err_buf)
                _rc = 1
    except Exception:
        traceback.print_exc(file=_err_buf)
        _rc = 1
    finally:
        try:
            os.chdir(_prev_cwd)
        except Exception:
            try:
                os.chdir(_ORIG_CWD)
            except Exception:
                pass
        for _k in _added_env:
            os.environ.pop(_k, None)
        for _k, _v in _saved_env.items():
            os.environ[_k] = _v
    _payload = json.dumps({
        "id": _rid,
        "exit_code": _rc,
        "stdout": _out_buf.getvalue(),
        "stderr": _err_buf.getvalue(),
    }, ensure_ascii=False)
    _REAL_OUT.write(_SENTINEL + _rid + " " + _payload + "\n")
    _REAL_OUT.flush()
'''

_NODE_WORKER_BOOTSTRAP = r'''
const readline = require("readline");
const path = require("path");
const Module = require("module");
const SENTINEL = "__CHIMERA_WARM_RES__";
const ORIG_CWD = process.cwd();
const REAL_STDOUT_WRITE = process.stdout.write.bind(process.stdout);
const REAL_STDERR_WRITE = process.stderr.write.bind(process.stderr);
const REAL_EXIT = process.exit;

class WarmExit extends Error {
  constructor(code) { super("WarmExit"); this.code = Number.isInteger(code) ? code : (code ? 1 : 0); }
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });

rl.on("line", (line) => {
  const trimmed = line.trim();
  if (!trimmed) return;
  let req;
  try { req = JSON.parse(trimmed); } catch { return; }
  const rid = String(req.id || "");
  const code = String(req.code || "");
  const cwd = req.cwd || ORIG_CWD;
  const envOv = (req.env && typeof req.env === "object") ? req.env : {};

  const prevCwd = process.cwd();
  // Node uses exitCode on normal return and on process.exit() without
  // an argument. Scope both behaviors to this evaluation only.
  const previousExitCode = process.exitCode;
  process.exitCode = undefined;
  const savedEnv = {};
  const addedEnv = [];
  let outStr = "";
  let errStr = "";
  let rc = 0;

  process.stdout.write = (chunk, enc, cb) => {
    outStr += Buffer.isBuffer(chunk) ? chunk.toString(typeof enc === "string" ? enc : "utf8") : String(chunk);
    if (typeof enc === "function") enc();
    else if (typeof cb === "function") cb();
    return true;
  };
  process.stderr.write = (chunk, enc, cb) => {
    errStr += Buffer.isBuffer(chunk) ? chunk.toString(typeof enc === "string" ? enc : "utf8") : String(chunk);
    if (typeof enc === "function") enc();
    else if (typeof cb === "function") cb();
    return true;
  };
  process.exit = (codeArg) => {
    if (codeArg !== undefined) process.exitCode = codeArg;
    throw new WarmExit(process.exitCode ?? 0);
  };

  try {
    for (const [k, v] of Object.entries(envOv)) {
      if (Object.prototype.hasOwnProperty.call(process.env, k)) savedEnv[k] = process.env[k];
      else addedEnv.push(k);
      process.env[k] = String(v);
    }
    if (cwd) process.chdir(cwd);
    const localFilename = path.join(process.cwd(), "[eval].js");
    const localRequire = Module.createRequire(localFilename);
    const fn = new Function("require", "__filename", "__dirname", code);
    fn(localRequire, localFilename, process.cwd());
    rc = process.exitCode ?? 0;
  } catch (err) {
    if (err instanceof WarmExit) {
      rc = err.code;
    } else {
      errStr += ((err && err.stack) ? err.stack : String(err)) + "\n";
      rc = 1;
    }
  } finally {
    process.stdout.write = REAL_STDOUT_WRITE;
    process.stderr.write = REAL_STDERR_WRITE;
    process.exit = REAL_EXIT;
    process.exitCode = previousExitCode;
    try { process.chdir(prevCwd); } catch { try { process.chdir(ORIG_CWD); } catch {} }
    for (const k of addedEnv) delete process.env[k];
    for (const [k, v] of Object.entries(savedEnv)) process.env[k] = v;
  }

  const payload = JSON.stringify({ id: rid, exit_code: rc, stdout: outStr, stderr: errStr });
  REAL_STDOUT_WRITE(SENTINEL + rid + " " + payload + "\n");
});
'''


def _kill_proc_tree(proc: subprocess.Popen[str]) -> None:
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_NO_WINDOW,
                timeout=3.0,
                check=False,
            )
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=1.5)
    except Exception:
        pass


class _PersistentWorker:
    """Single thread-serialized persistent interpreter worker."""

    def __init__(self, runtime: str, executable: str) -> None:
        self.runtime = runtime
        self.executable = executable
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._q: queue.Queue[str | None] = queue.Queue()
        self._reader: threading.Thread | None = None
        self.jobs_run = 0
        self._environment = None
        self.last_used = 0.0
        self.spawns = 0
        self.recycles = 0

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _start_locked(self) -> bool:
        self._stop_locked()
        if self.runtime == "node":
            cmd = [self.executable, "-e", _NODE_WORKER_BOOTSTRAP]
        elif self.runtime == "powershell":
            cmd = [self.executable, "-NoProfile", "-NonInteractive", "-Command", _PS_WORKER_BOOTSTRAP]
        else:
            cmd = [self.executable, "-c", _PY_WORKER_BOOTSTRAP]
        kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if os.name == "nt":
            kwargs["creationflags"] = _NO_WINDOW | _BELOW_NORMAL
        else:
            kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen(cmd, **kwargs)
        except OSError:
            return False

        self._proc = proc
        self._q = queue.Queue()
        self.jobs_run = 0
        self.spawns += 1
        self.last_used = time.monotonic()

        def _pump(p: subprocess.Popen[str], q: queue.Queue[str | None]) -> None:
            try:
                assert p.stdout is not None
                for ln in p.stdout:
                    q.put(ln)
            except Exception:
                pass
            finally:
                q.put(None)

        t = threading.Thread(target=_pump, args=(proc, self._q), daemon=True)
        t.start()
        self._reader = t
        return True

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._reader = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            _kill_proc_tree(proc)

    def reap_if_idle(self, idle_s: float = _IDLE_REAP_S) -> bool:
        with self._lock:
            if self.is_alive() and (time.monotonic() - self.last_used) >= idle_s:
                self._stop_locked()
                return True
            return False

    def close(self) -> None:
        with self._lock:
            self._stop_locked()

    def execute(
        self,
        code: str,
        *,
        cwd: str,
        env_overrides: dict[str, str] | None,
        timeout_s: float,
    ) -> dict[str, Any] | None:
        from .verification_inputs import environment_id
        with self._lock:
            current = environment_id()
            if not self.is_alive() or self.jobs_run >= _MAX_JOBS_PER_WORKER or current != self._environment:
                if self.is_alive():
                    self.recycles += 1
                if not self._start_locked():
                    return None
                self._environment = current
            assert self._proc is not None and self._proc.stdin is not None
            rid = uuid.uuid4().hex
            req = {
                "id": rid,
                "code": code,
                "cwd": cwd,
                "env": env_overrides or {},
            }
            try:
                self._proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
                self._proc.stdin.flush()
            except Exception:
                self.recycles += 1
                self._stop_locked()
                return None

            deadline = time.monotonic() + max(0.5, float(timeout_s))
            prefix = _SENTINEL_PREFIX + rid + " "
            while True:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    self.recycles += 1
                    self._stop_locked()
                    return {
                        "exit_code": 124,
                        "stdout": "",
                        "stderr": f"warm_worker_{self.runtime}_timeout({timeout_s}s)",
                        "timed_out": True,
                        "pipe_detached": False,
                        "engine": f"warm-pool-{self.runtime}",
                    }
                try:
                    line = self._q.get(timeout=min(0.25, rem))
                except queue.Empty:
                    if not self.is_alive():
                        self.recycles += 1
                        self._stop_locked()
                        return None
                    continue
                if line is None:
                    self.recycles += 1
                    self._stop_locked()
                    return None
                if line.startswith(prefix):
                    raw_json = line[len(prefix):].strip()
                    try:
                        parsed = json.loads(raw_json)
                    except json.JSONDecodeError:
                        self.recycles += 1
                        self._stop_locked()
                        return None
                    if parsed.get("id") != rid:
                        self.recycles += 1
                        self._stop_locked()
                        return None
                    self.jobs_run += 1
                    self.last_used = time.monotonic()
                    return {
                        "exit_code": int(parsed.get("exit_code", 0)),
                        "stdout": str(parsed.get("stdout") or ""),
                        "stderr": str(parsed.get("stderr") or ""),
                        "timed_out": False,
                        "pipe_detached": False,
                        "engine": f"warm-pool-{self.runtime}",
                    }


class WarmWorkerPool:
    """Lazy persistent worker pool for `node -e` and `python -c` fast-path execution."""

    def __init__(self, *, enabled: bool = True) -> None:
        self.enabled = enabled
        self._lock = threading.Lock()
        self._workers: dict[str, _PersistentWorker] = {}
        self._stats = {
            "hits": 0,
            "fallbacks": 0,
            "timeouts": 0,
            "warm_ms_total": 0.0,
            "node_hits": 0,
            "python_hits": 0,
            "powershell_hits": 0,
        }

    @staticmethod
    def classify_argv(argv: list[str], *, stdin_bytes: bytes | None) -> tuple[str, str, str] | None:
        """Return `(runtime, resolved_exe, code)` if eligible for warm pool, else `None`."""
        if stdin_bytes is not None or not isinstance(argv, list) or len(argv) < 3:
            return None
        exe_raw = argv[0]
        stem = Path(exe_raw).stem.lower()
        if stem in ("powershell", "pwsh") and os.name == "nt":
            # Accept optional benign flags before `-Command`/`-c` `<code>`
            idx = 1
            while idx < len(argv) - 2:
                tok = str(argv[idx]).lower()
                if tok in ("-noprofile", "-noninteractive", "-nologo", "-nop"):
                    idx += 1
                elif tok in ("-executionpolicy", "-ep") and idx + 1 < len(argv) - 2:
                    idx += 2
                else:
                    return None
            if idx != len(argv) - 2:
                return None
            flag, code = str(argv[idx]).lower(), argv[idx + 1]
            if flag not in ("-command", "-c") or not isinstance(code, str) or not code or len(code) > _MAX_CODE_CHARS:
                return None
            if _PS_FALLBACK_RE.search(code):
                return None
            resolved = shutil.which(exe_raw) if not Path(exe_raw).is_file() else exe_raw
            if not resolved:
                return None
            return ("powershell", resolved, code)
        if len(argv) != 3:
            return None
        flag, code = argv[1], argv[2]
        if not isinstance(code, str) or not code or len(code) > _MAX_CODE_CHARS:
            return None
        if stem == "node" and flag in ("-e", "--eval"):
            if _NODE_FALLBACK_RE.search(code) or re.search(r"\brequire\b|\bprocess\.env\b", code):
                return None
            resolved = shutil.which(exe_raw) if not Path(exe_raw).is_file() else exe_raw
            if not resolved:
                return None
            return ("node", resolved, code)
        if stem in ("python", "python3") and flag == "-c":
            # Imported project modules and inherited environment are runtime
            # state. Give such jobs a fresh interpreter instead of reusing
            # sys.modules or a worker's private environment.
            if _PY_FALLBACK_RE.search(code) or re.search(
                r"\b(?:import|from|__import__|exec|eval|globals|environ)\b", code
            ):
                return None
            if Path(exe_raw).is_file():
                resolved = exe_raw
            else:
                resolved = shutil.which(exe_raw) or sys.executable
            if not resolved:
                return None
            return ("python", resolved, code)
        return None

    def try_run(
        self,
        argv: list[str],
        *,
        cwd: str | Path,
        stdin_bytes: bytes | None = None,
        env_overrides: dict[str, str] | None = None,
        timeout_s: float = 30.0,
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        classified = self.classify_argv(argv, stdin_bytes=stdin_bytes)
        if classified is None:
            return None
        runtime, exe, code = classified
        key = f"{runtime}:{os.path.normcase(os.path.abspath(exe))}"
        with self._lock:
            worker = self._workers.get(key)
            if worker is None:
                worker = _PersistentWorker(runtime, exe)
                self._workers[key] = worker

        t0 = time.perf_counter()
        res = worker.execute(
            code,
            cwd=str(Path(cwd).resolve()),
            env_overrides=env_overrides,
            timeout_s=timeout_s,
        )
        dt_ms = (time.perf_counter() - t0) * 1000.0
        if res is None:
            with self._lock:
                self._stats["fallbacks"] += 1
            return None

        with self._lock:
            self._stats["hits"] += 1
            self._stats["warm_ms_total"] += dt_ms
            if runtime == "node":
                self._stats["node_hits"] += 1
            elif runtime == "powershell":
                self._stats["powershell_hits"] += 1
            else:
                self._stats["python_hits"] += 1
            if res.get("timed_out"):
                self._stats["timeouts"] += 1
        res["warm_pool_hit"] = True
        return res

    def reap_idle(self, idle_s: float = _IDLE_REAP_S) -> int:
        reaped = 0
        with self._lock:
            workers = list(self._workers.values())
        for w in workers:
            if w.reap_if_idle(idle_s):
                reaped += 1
        return reaped

    def close(self) -> None:
        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
        for w in workers:
            w.close()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._stats)
            workers = list(self._workers.values())
        hits = st["hits"]
        return {
            "enabled": self.enabled,
            "hits": hits,
            "node_hits": st["node_hits"],
            "python_hits": st["python_hits"],
            "powershell_hits": st["powershell_hits"],
            "fallbacks": st["fallbacks"],
            "timeouts": st["timeouts"],
            "avg_warm_ms": round(st["warm_ms_total"] / hits, 2) if hits > 0 else 0.0,
            "active_workers": sum(1 for w in workers if w.is_alive()),
            "spawns": sum(w.spawns for w in workers),
            "recycles": sum(w.recycles for w in workers),
        }


_GLOBAL_WARM_POOL = WarmWorkerPool(enabled=True)
atexit.register(_GLOBAL_WARM_POOL.close)


def get_warm_worker_pool() -> WarmWorkerPool:
    return _GLOBAL_WARM_POOL
