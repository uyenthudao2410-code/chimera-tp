"""Build from a clean staging directory, install offline and verify the platform-specific AXIOM wheel."""

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import venv
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def check(command, *, cwd, env=None, timeout=420):
    process = subprocess.run(list(map(str, command)), cwd=cwd, env=env, timeout=timeout,
                             text=True, encoding="utf-8", errors="replace", capture_output=True)
    if process.returncode:
        raise RuntimeError(f"{command[1:]} returned {process.returncode}\n{process.stdout[-3000:]}\n{process.stderr[-3000:]}")
    return process.stdout


def _isolated_runtime_env():
    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "CHIMERA_AXIOM_ALLOW_WX"}}
    env["PYTHONUTF8"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    for key in ("NO_PROXY", "no_proxy"):
        items = [part.strip() for part in env.get(key, "").split(",") if part.strip()]
        for host in ("127.0.0.1", "localhost"):
            if host not in items:
                items.append(host)
        env[key] = ",".join(items)
    return env


_HARDENING_RUNNER = """import contextlib, importlib.util, inspect, json, os, pathlib, re, sys, tempfile, types
import chimera_tp
assert pathlib.Path(chimera_tp.__file__).is_relative_to(sys.prefix), chimera_tp.__file__
if "pytest" not in sys.modules:
    try:
        import pytest  # noqa: F401
    except ImportError:
        shim = types.ModuleType("pytest")
        @contextlib.contextmanager
        def _raises(expected, *, match=None):
            try:
                yield
            except expected as exc:
                if match is not None and re.search(match, str(exc)) is None:
                    raise AssertionError(f"pattern {match!r} did not match {str(exc)!r}") from exc
            else:
                raise AssertionError(f"did not raise {expected!r}")
        shim.raises = _raises
        sys.modules["pytest"] = shim

class _MiniMonkeyPatch:
    def __init__(self):
        self._undo = []
    def setattr(self, target, name, value):
        sentinel = object()
        old = getattr(target, name, sentinel)
        setattr(target, name, value)
        self._undo.append((target, name, old, sentinel))
    def delattr(self, target, name, raising=True):
        sentinel = object()
        old = getattr(target, name, sentinel)
        if old is sentinel:
            if raising:
                raise AttributeError(name)
            return
        delattr(target, name)
        self._undo.append((target, name, old, sentinel))
    def setenv(self, name, value):
        sentinel = object()
        old = os.environ.get(name, sentinel)
        os.environ[name] = value
        self._undo.append(("env", name, old, sentinel))
    def delenv(self, name, raising=True):
        sentinel = object()
        old = os.environ.get(name, sentinel)
        if old is sentinel:
            if raising:
                raise KeyError(name)
            return
        del os.environ[name]
        self._undo.append(("env", name, old, sentinel))
    def undo(self):
        for target, name, old, sentinel in reversed(self._undo):
            if target == "env":
                if old is sentinel:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = old
            elif old is sentinel:
                delattr(target, name)
            else:
                setattr(target, name, old)
        self._undo.clear()

test_file = pathlib.Path(sys.argv[1]).resolve()
spec = importlib.util.spec_from_file_location("test_axiom_hardening", test_file)
assert spec is not None and spec.loader is not None
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
funcs = [obj for name, obj in mod.__dict__.items() if name.startswith("test_") and callable(obj)]
assert len(funcs) >= 1, "no hardening tests discovered"
for fn in funcs:
    sig = inspect.signature(fn)
    mp = _MiniMonkeyPatch()
    with tempfile.TemporaryDirectory(prefix="axiom-hardening-") as td:
        kwargs = {}
        for pname in sig.parameters:
            if pname == "tmp_path":
                kwargs[pname] = pathlib.Path(td)
            elif pname == "monkeypatch":
                kwargs[pname] = mp
            else:
                raise RuntimeError(f"unsupported fixture {pname!r} in {fn.__name__}")
        try:
            fn(**kwargs)
        finally:
            mp.undo()
print(json.dumps(dict(passed=len(funcs), names=[f.__name__ for f in funcs], from_venv=True)))
"""


def verify(args):
    env = dict(os.environ, PYTHONPATH=str(args.tools.resolve()), PYTHONUTF8="1", PYTHONNOUSERSITE="1")
    pip_env = {**env, "PYTHONPATH": str(args.pip.resolve()) + os.pathsep + env["PYTHONPATH"]}
    run_env = _isolated_runtime_env()
    args.dist.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="axiom-wheel-") as tmp:
        base = Path(tmp)
        src = base/"source"
        src.mkdir()
        for name in ("pyproject.toml", "setup.py", "README.md", "LICENSE", "chimera_genesis.py"):
            if (ROOT/name).exists():
                shutil.copy2(ROOT/name, src/name)
        shutil.copytree(ROOT/"chimera_tp", src/"chimera_tp", ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.prev"))
        env["SOURCE_DATE_EPOCH"] = "1796169600"
        build = [sys.executable, "setup.py", "-q", "bdist_wheel", "--dist-dir", str(base/"wheels")]
        check(build, cwd=src, env=env)
        wheel, = (base/"wheels").glob("*.whl")
        with zipfile.ZipFile(wheel) as archive:
            names = archive.namelist()
            tags = archive.read(next(n for n in names if n.endswith(".dist-info/WHEEL"))).decode().splitlines()
        suffix = ".dll" if os.name == "nt" else ".so"
        abi = "win_amd64" if os.name == "nt" else "linux_x86_64"
        assert f"Tag: py3-none-{abi}" in tags and "Root-Is-Purelib: false" in tags
        assert f"chimera_tp/platform/frontier/_axiom_numeric{suffix}" in names
        assert "chimera_tp/platform/frontier/oram_channel.py" in names
        assert "chimera_tp/platform/frontier/axiom_reactor.ptx" in names
        assert not any(n.endswith(".so" if os.name == "nt" else ".dll") for n in names)
        venv.EnvBuilder(with_pip=False).create(base/"venv")
        python = base/"venv"/("Scripts/python.exe" if os.name=="nt" else "bin/python")
        install = [python, "-m", "pip", "--disable-pip-version-check", "install", "--no-index", "--no-deps", wheel]
        check(install, cwd=base, env=pip_env)
        probe = """import json, sys, pathlib
from chimera_tp import __file__ as location
from chimera_tp.platform.frontier import silicon_forge
from chimera_tp.platform.frontier.vdf_arithmetic import _library
from chimera_tp import native
caps = silicon_forge.capabilities()
assert pathlib.Path(location).is_relative_to(sys.prefix)
assert caps["native"] is True and caps["dispatch"] == "native_dll"
assert caps["wx_enabled"] is False and caps["wx_plans"] == []
assert "chimera_tp.platform.frontier.wx_arithmetic" not in sys.modules
out_gf = silicon_forge.gf64_batch([1, 2, 3, 4], [5, 6, 7, 8])
out_aff = silicon_forge.affine_bytes(bytes(range(64)), 0x0102040810204080)
out_ntt = silicon_forge.transform([1, 2, 3, 4])
assert len(out_gf) == 4 and out_aff == bytes(range(64)) and silicon_forge.transform(out_ntt, inverse=True) == [1, 2, 3, 4]
assert "chimera_tp.platform.frontier.wx_arithmetic" not in sys.modules
from chimera_tp.platform.frontier import wx_arithmetic
assert wx_arithmetic._PLANS == {}
print(json.dumps(dict(isa=caps, wx_plans_cache_len=len(wx_arithmetic._PLANS), native_core=native._DLL is not None, libcrypto=bool(_library()), from_venv=True)))"""
        installed = json.loads(check([python, "-I", "-c", probe], cwd=base, env=run_env))
        for test in ("test_axiom_control.py", "test_axiom_storage.py"):
            check([python, "-I", ROOT/"tests"/test], cwd=base, env=run_env)
        hardening = json.loads(
            check([python, "-I", "-c", _HARDENING_RUNNER, ROOT/"tests"/"test_axiom_hardening.py"], cwd=base, env=run_env)
        )
        fallback = """import json
from unittest.mock import patch
from chimera_tp.platform.frontier.axiom_zero import dispatch
from chimera_tp.platform.frontier.vdf_chronos import prove, verify
from chimera_tp.platform.frontier import silicon_forge, vdf_arithmetic, wx_arithmetic
from chimera_tp import native
with patch.object(silicon_forge, '_lib', return_value=None), patch.object(vdf_arithmetic, '_library', return_value=None), patch.object(native,'_DLL',None):
    n = dispatch('axiom_silicon', dict(op='ntt', values=[1,2,3,4]))
    inverse = dispatch('axiom_silicon', dict(op='ntt', values=n['result'], inverse=True))
    data=dispatch('axiom_oram',dict(count=8,block_bytes=4,operations=[dict(id=1,data_hex='deadbeef'),dict(id=1)]))
    fb_caps = silicon_forge.capabilities()
    assert inverse['result']==[1,2,3,4] and data['prior_values'] == ['00000000','deadbeef']
    assert verify(b'portable',192,prove(b'portable',192))
    assert fb_caps['native'] is False and fb_caps['dispatch'] == 'python_fallback'
    assert fb_caps['wx_enabled'] is False and fb_caps['wx_plans'] == [] and wx_arithmetic._PLANS == {}
    print(json.dumps(dict(ntt_roundtrip=True, oram_roundtrip=True, vdf=True, native=False, wx_enabled=False)))"""
        portable = json.loads(check([python, "-I", "-c", fallback], cwd=base, env=run_env))
        benchmark = [python, "-I", ROOT/"scripts/bench_axiom_zero.py", "--steps", "20000", "--out", args.result.resolve()]
        if args.hardware:
            benchmark.append("--hardware")
        check(benchmark, cwd=base, env=run_env)
        digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
        dest = args.dist/wheel.name
        if dest.exists() and hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
            raise FileExistsError(dest)
        if not dest.exists():
            shutil.copy2(wheel,dest)
        return dict(ok=True, wheel=dest.name, sha256=digest, bytes=dest.stat().st_size, tags=tags,
                    tests_exit=0, hardening_tests=hardening["passed"], fallback_exit=0,
                    build_exit=0, install_exit=0, benchmark_exit=0, host=platform.platform(), installed=installed,
                    fallback=portable, tests=["test_axiom_control", "test_axiom_storage", "test_axiom_hardening"],
                    result=args.result.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tools", type=Path, required=True, help="directory containing setuptools and wheel")
    parser.add_argument("--pip", type=Path, required=True, help="pip wheel for the isolated installer")
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--hardware", action="store_true")
    options = parser.parse_args()
    receipt = verify(options)
    with options.receipt.open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps(receipt, ensure_ascii=True))
