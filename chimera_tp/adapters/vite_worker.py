"""Build an opted-in Vite project in a private Chimera guest. Standalone standard-library worker."""

from __future__ import annotations

import base64
import hashlib
from html.parser import HTMLParser
import json
import ntpath
import os
from pathlib import Path, PureWindowsPath
import shutil
import subprocess
import sys
import time
from urllib.parse import urlsplit
import zipfile


def tree_digest(manifest):
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def file_digest(path, algorithm="sha256"):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, algorithm).hexdigest()


def under(root, name):
    if not isinstance(name, str) or not name or "\\" in name or ":" in name or "\x00" in name:
        raise ValueError(f"invalid relative path: {name!r}")
    parts = name.split("/")
    reserved = getattr(ntpath, "isreserved", None)
    if any(part in {"", ".", ".."} or part.endswith((" ", "."))
           or any(ord(char) < 32 or char in '<>"|?*' for char in part)
           or (reserved(part) if reserved else PureWindowsPath(part).is_reserved()) for part in parts):
        raise ValueError(f"invalid relative path: {name!r}")
    path = root.joinpath(*parts)
    if path.resolve() != path or not path.is_relative_to(root):
        raise ValueError(f"linked project path: {name!r}")
    return path


def inventory(root):
    if not root.is_dir():
        raise FileNotFoundError(root)
    files = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        under(root, name)
        if path.is_file():
            files[name] = file_digest(path)
    return files


class EntryAssets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = set()

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in ("href", "src") and value and value.startswith("/assets/"):
                self.paths.add(value.lstrip("/"))


def checked_command(args, directory, env, timeout):
    started = time.perf_counter()
    result = subprocess.run(args, cwd=directory, env=env, capture_output=True, text=True, timeout=timeout)
    print(json.dumps({"command": args, "exit": result.returncode,
                      "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
                      "output_tail": (result.stdout + result.stderr)[-1600:]}), flush=True)
    result.check_returncode()


def prepare_dependencies(web, scratch):
    home = scratch / "vite-build"
    home.mkdir(mode=0o700)
    dep = home / "deps"
    dep.mkdir()
    for name in ("package.json", "package-lock.json"):
        shutil.copyfile(web / name, dep / name)
    lock = json.loads((dep / "package-lock.json").read_bytes())
    cache = web.parent / ".npm-cache"
    restored = set()
    for name, entry in lock["packages"].items():
        if not name:
            continue
        url = urlsplit(entry["resolved"])
        algo, encoded = entry["integrity"].split("-", 1)
        if (url.scheme, url.hostname, algo) != ("https", "registry.npmjs.org", "sha512"):
            raise ValueError(f"expected a pinned npm registry package: {name}")
        digest = base64.b64decode(encoded, validate=True).hex()
        relative = Path("_cacache/content-v2/sha512") / digest[:2] / digest[2:4] / digest[4:]
        source = Path.home() / ".npm" / relative
        if digest not in restored and source.is_file() and file_digest(source, "sha512") == digest:
            dest = cache / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
            restored.add(digest)
    env = {
        "PATH": os.environ["PATH"], "HOME": str(home), "LC_ALL": "C.UTF-8",
        "npm_config_cache": str(cache), "npm_config_registry": "https://registry.npmjs.org/",
        "npm_config_https_proxy": "http://127.0.0.1:9781", "npm_config_proxy": "http://127.0.0.1:9781",
        "npm_config_update_notifier": "false", "npm_config_audit": "false", "npm_config_fund": "false",
        "npm_config_fetch_retries": "0", "npm_config_fetch_timeout": "20000", "npm_config_maxsockets": "2",
        "UV_THREADPOOL_SIZE": "1", "GOMAXPROCS": "1", "RAYON_NUM_THREADS": "1",
        "NODE_OPTIONS": "--v8-pool-size=1 --max-old-space-size=192 --max-semi-space-size=4",
    }
    print(json.dumps({"node": subprocess.check_output(["node", "--version"], env=env, text=True).strip(),
                      "npm": subprocess.check_output(["npm", "--version"], env=env, text=True).strip(),
                      "cached_packages": len(restored)}), flush=True)
    checked_command(["npm", "ci", "--ignore-scripts", "--prefer-offline", "--no-audit", "--no-fund"],
                    dep, env, 85)
    (web / "node_modules").symlink_to(dep / "node_modules", target_is_directory=True)
    return env


def run_guest(*, return_tree=False):
    work = Path.cwd().resolve()
    scratch = Path("/mnt/chimera-dev") / f".chimera-jobs-{os.getuid()}"
    if work.parent != scratch or not work.name.startswith("job-"):
        raise RuntimeError("build must run inside the private mounted guest workspace")
    manifest = json.loads((work / "inputs.json").read_bytes())
    for name, digest in manifest.items():
        if file_digest(under(work, name)) != digest:
            raise ValueError(f"input checksum changed: {name}")
    print(json.dumps({"workspace": str(work), "inputs": len(manifest),
                      "source_sha256": tree_digest(manifest)}), flush=True)
    web = work / "web"
    env = prepare_dependencies(web, work)
    scripts = json.loads((web / "package.json").read_bytes())["scripts"]
    script = "build:local" if "build:local" in scripts else "build"
    checked_command(["npm", "run", script], web, env, 75)
    built = inventory(web / "dist")
    public = inventory(web / "public")
    if any(built.get(name) != digest for name, digest in public.items()):
        raise RuntimeError("public file missing or changed in dist")
    links = EntryAssets()
    links.feed((web / "dist/index.html").read_text(encoding="utf-8"))
    if not any(name.endswith(".js") for name in links.paths) or not links.paths.issubset(built):
        raise RuntimeError("generated HTML has an incomplete asset manifest")
    if return_tree:
        # Public assets are already in the verified input snapshot at the sender.
        # Transfer only generated files inside the existing bounded artifact channel.
        manifest_bytes = json.dumps({"input_sha256": tree_digest(manifest), "files": built},
                                    sort_keys=True, separators=(",", ":")).encode()
        with zipfile.ZipFile(work / "result.zip", "x", zipfile.ZIP_STORED) as archive:
            archive.writestr("tree.json", manifest_bytes)
            for name in sorted(built.keys() - public.keys()):
                archive.write(under(web / "dist", name), "generated/" + name)
    print(json.dumps({"output_sha256": tree_digest(built), "files": len(built), "public_files": len(public),
                      "bytes": sum((web / "dist" / name).stat().st_size for name in built),
                      "entry_assets": sorted(links.paths)}), flush=True)


if __name__ == "__main__":
    run_guest(return_tree=sys.argv[1:] == ["--return-tree"])
