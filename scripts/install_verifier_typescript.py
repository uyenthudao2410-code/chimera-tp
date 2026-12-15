"""Install only the pinned compiler, standard declarations and notices.

Obtain typescript-5.9.3.tgz with npm pack typescript@5.9.3 --ignore-scripts.
No npm lifecycle hooks, global packages, PATH or project files are modified.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import re
import sys
import tarfile
import tempfile
from pathlib import Path

VERSION = "5.9.3"
INTEGRITY = ("jl1vZzPDinLr9eUt3J/t7V6FgNEw9QjvBPdysz9KfQDD41fQrC2Y4vKQdiaUpFT4"
             "bXlb1RHhLpp8wtm6M5TgSw==")
TREE = "503275fd8a0c935f549fa7cae1cc9824d631aa282e75668440b1f35a594d7650"
ENTRIES = re.compile(r"package/(?:lib/(?:lib[.a-z0-9-]*\.d\.ts|typescript\.js)"
                     r"|package\.json|LICENSE\.txt|ThirdPartyNoticeText\.txt)")


def verify(root):
    rows = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or path.resolve(strict=True) != path:
            raise ValueError("redirected toolchain entry")
        if path.is_file():
            name = path.relative_to(root).as_posix()
            if not ENTRIES.fullmatch("package/" + name) or path.stat().st_size > 12 << 20:
                raise ValueError("unexpected toolchain entry")
            rows.append((name, hashlib.sha256(path.read_bytes()).hexdigest()))
    digest = hashlib.sha256(json.dumps(sorted(rows), separators=(",", ":")).encode()).hexdigest()
    if digest != TREE:
        raise ValueError("incomplete or modified compiler package")
    return dict(version=VERSION, files=len(rows), sha256=digest)


def install(archive, parent):
    destination = parent / ("typescript-" + VERSION)
    if destination.exists():
        return dict(installed=False, **verify(destination))
    if len(archive) != 4377468 or hashlib.sha512(archive).digest() != base64.b64decode(INTEGRITY):
        raise ValueError("unexpected archive, expected typescript-5.9.3.tgz")
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent, prefix=".typescript-") as temp:
        stage = Path(temp) / "package"
        (stage / "lib").mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            for member in tar:
                if member.isfile() and ENTRIES.fullmatch(member.name):
                    path = stage / member.name.removeprefix("package/")
                    with path.open("xb") as out:
                        out.write(tar.extractfile(member).read())
        verify(stage)
        stage.rename(destination)
    return dict(installed=True, **verify(destination))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", help="Path to the npm archive or - to read stdin")
    args = parser.parse_args()
    parent = Path.home() / ".chimera" / "toolchains"
    if args.archive == "-":
        data = sys.stdin.buffer.read(4377469)
    else:
        with Path(args.archive).open("rb") as source:
            data = source.read(4377469)
    print(json.dumps(install(data, parent)))


if __name__ == "__main__":
    main()
