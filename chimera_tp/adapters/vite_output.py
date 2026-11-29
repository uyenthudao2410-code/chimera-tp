"""Verify and install the output of an opted-in Vite build in its project."""

from __future__ import annotations

from contextlib import contextmanager
import io
import json
from pathlib import Path
import re
import shutil
import tempfile
import zipfile

from ..platform.agent_workspace import file_lock
from ..platform.build_snapshot import MAX_FILES, artifact_bytes
from ..platform.build_worker import ARTIFACT_LIMIT
from .vite_worker import inventory, tree_digest, under


@contextmanager
def output_lock(web: Path):
    state = under(web, ".chimera-vite")
    state.mkdir(mode=0o700, exist_ok=True)
    expected = b"chimera.vite.output/1\n"
    marker = under(state, "owner")
    if not marker.exists() and any(state.iterdir()):
        raise ValueError(f"unrecognized build state directory: {state}")
    if not marker.exists():
        try:
            with marker.open("xb") as stream:
                stream.write(expected)
        except FileExistsError:
            pass
    if marker.read_bytes() != expected:
        raise ValueError(f"unrecognized build state directory: {state}")
    with file_lock(under(state, "lock")):
        previous, output = under(state, "previous"), under(web, "dist")
        if previous.exists() and not previous.is_dir():
            raise ValueError("invalid previous build directory")
        if previous.exists() and not output.exists():
            previous.rename(output)
        if output.exists() and not output.is_dir():
            raise ValueError("dist is not a directory")
        yield state


def restore(artifact, source, destination, *, input_sha256, output_sha256):
    data = artifact_bytes(artifact, ARTIFACT_LIMIT)
    public = inventory(source)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = archive.infolist()
        entries = {info.filename for info in infos}
        if (len(entries) != len(infos) or len(entries) > MAX_FILES + 1 or "tree.json" not in entries
                or any(info.compress_type != zipfile.ZIP_STORED or info.file_size > len(data) for info in infos)):
            raise ValueError("invalid build archive")
        manifest = json.loads(archive.read("tree.json"))
        files = manifest["files"]
        if (manifest["input_sha256"] != input_sha256 or not isinstance(files, dict)
                or not 0 < len(files) <= MAX_FILES or tree_digest(files) != output_sha256
                or "index.html" not in files or not public.keys() <= files.keys()):
            raise ValueError("build result does not match its input or output receipt")
        if len({name.casefold() for name in files}) != len(files):
            raise ValueError("output filenames overlap on Windows")
        if entries != {"tree.json"} | {"generated/" + name for name in files.keys() - public.keys()}:
            raise ValueError("archive differs from declared outputs")
        for name, digest in files.items():
            if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
                raise ValueError("invalid output digest")
            out = under(destination, name)
            out.parent.mkdir(parents=True, exist_ok=True)
            if name in public:
                if public[name] != digest:
                    raise ValueError(f"public input differs from the build: {name}")
                shutil.copyfile(under(source, name), out)
            else:
                with archive.open("generated/" + name) as item, out.open("xb") as target:
                    shutil.copyfileobj(item, target)
    if inventory(destination) != files:
        raise ValueError("restored build output differs from the worker")
    return {"files": len(files), "public_reused": len(public), "returned_files": len(files) - len(public),
            "transfer_bytes": len(data), "sha256": output_sha256}


def install(candidate, output, state, initial):
    """Run under output_lock. Retain one previous dist and recover interrupted renames on retry."""
    current = inventory(output) if output.exists() else None
    if current != initial:
        raise RuntimeError("another producer changed dist during the build")
    if current is not None and current == inventory(candidate):
        return "identical"

    previous = under(state, "previous")
    with tempfile.TemporaryDirectory(prefix="rotation-", dir=state) as temp:
        older = Path(temp) / "before-previous"
        if previous.exists():
            previous.rename(older)
        try:
            if current is not None:
                output.rename(previous)
            try:
                candidate.rename(output)
            except OSError:
                if current is not None:
                    previous.rename(output)
                raise
        except OSError:
            if older.exists() and not previous.exists():
                older.rename(previous)
            raise
    return "installed"
