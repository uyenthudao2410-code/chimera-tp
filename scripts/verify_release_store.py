"""Audit the legacy release CAS. A single repair needs two independent byte sources.

Run without --restore to read only. A repair requires a reference file matching
the expected digest and another existing file sharing the damaged inode. Only
the CAS name is rebound. The deployed file and its bytes must remain untouched.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _regular(path, *, directory=False):
    info = path.lstat()
    _require(stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode), "unexpected file type")
    _require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT, "reparse point")
    return info


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _key(digest):
    _require(isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest), "expected a SHA-256 digest")
    return digest


def inspect(root):
    store = root / ".cas"
    _regular(store, directory=True)
    bad = []
    size = count = linked = 0
    for folder in sorted(store.iterdir()):
        if not re.fullmatch("[a-f0-9]{2}", folder.name):
            continue
        _regular(folder, directory=True)
        for path in sorted(folder.iterdir()):
            if path.name.startswith("."):
                continue
            expected = _key(path.name)
            _require(expected[:2] == folder.name, "incorrect shard")
            before = _regular(path)
            observed = _digest(path)
            after = _regular(path)
            _require(os.path.samestat(before, after) and before.st_size == after.st_size
                     and before.st_mtime_ns == after.st_mtime_ns, "entry changed during audit")
            count += 1
            size += after.st_size
            linked += int(after.st_nlink > 1)
            if observed != expected:
                bad.append(dict(expected=expected, observed=observed, links=after.st_nlink, size=after.st_size))
    return dict(ok=not bad, count=count, linked=linked, bytes=size, mismatches=bad)


def restore(root, expected, observed, reference, witness):
    """Split a verified legacy hardlink. Do not edit through any shared descriptor."""
    expected, observed = _key(expected), _key(observed)
    _require(expected != observed, "entry does not need a repair")
    store = root / ".cas"
    shard = store / expected[:2]
    _regular(store, directory=True)
    _regular(shard, directory=True)
    target = shard / expected
    original = _regular(target)
    _regular(reference)
    _regular(witness)
    _require(not witness.resolve().is_relative_to(store.resolve()) and witness.samefile(target),
             "expected a separate live link outside the store")
    _require(original.st_nlink > 1 and _digest(witness) == observed, "unexpected live content")
    _require(not reference.samefile(target) and _digest(reference) == expected, "wrong recovery bytes")
    with tempfile.TemporaryDirectory(dir=shard, prefix=".repair-") as scratch:
        tmp = Path(scratch) / "replacement"
        with reference.open("rb") as source, tmp.open("xb") as dest:
            while block := source.read(65536):
                dest.write(block)
            dest.flush()
            os.fsync(dest.fileno())
        _require(_digest(tmp) == expected, "source changed while copying")
        _require(os.path.samestat(_regular(target), original) and witness.samefile(target)
                 and _digest(target) == observed, "CAS entry changed")
        os.replace(tmp, target)
    _require(not target.samefile(witness) and _digest(target) == expected, "CAS verification failed")
    _require(os.path.samestat(_regular(witness), original) and _digest(witness) == observed,
             "live file changed")
    return dict(expected=expected, live=observed, detached=True, links_before=original.st_nlink,
                links_after=target.stat().st_nlink)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="releases directory containing .cas")
    parser.add_argument("--restore", nargs=4, metavar=("EXPECTED", "OBSERVED", "REFERENCE", "WITNESS"))
    args = parser.parse_args()
    data = {"before": inspect(args.root)}
    if args.restore:
        expected, observed, reference, witness = args.restore
        data["repair"] = restore(args.root, expected, observed, Path(reference), Path(witness))
        data["after"] = inspect(args.root)
    print(json.dumps(data, allow_nan=False, sort_keys=True))
    return 0 if data.get("after", data["before"])["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
