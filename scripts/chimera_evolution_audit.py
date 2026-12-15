"""Read-only CHIMERA evolution receipt, or explicitly attested offline Akashic maintenance."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.request

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chimera_tp.omega_spine.akashic_cortex import _default_db_path, migrate_canonical_repos_and_detox
from chimera_tp.platform.rem_dreamer import audit_cartridge_metabolism, run_rem_cycle
from chimera_tp.platform.synapse_unifier import audit_sqlite_sprawl, safe_wal_checkpoint


_NODES = {"win_desktop": "http://127.0.0.1:9780", "svhome_phantom": "http://127.0.0.1:9789"}
_WIRE_LIMIT = 512 * 1024
_EGRESS_COUNTERS = ("requests_total", "connect_tunnels", "cache_hits", "etag_revalidated",
                    "coalesced_hits", "cache_entries", "cache_bytes", "peer_egress_rescues")
_L7_COUNTERS = ("requests", "hits", "etag_304", "coalesced", "cooldown_short_circuits",
                "dlp_blocked", "blocked_targets", "errors", "cache_bytes", "cache_entries")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _get_json(opener, url):
    try:
        with opener.open(url, timeout=4) as response:
            status = response.status
            if status != 200 or response.headers.get_content_type() != "application/json":
                return status, None
            raw = response.read(_WIRE_LIMIT + 1)
        value = json.loads(raw) if len(raw) <= _WIRE_LIMIT else None
        return status, value if isinstance(value, dict) else None
    except urllib.error.HTTPError as exc:
        with closing(exc):
            return exc.code, None
    except (OSError, ValueError):
        return None, None


def _dict(value):
    return value if isinstance(value, dict) else {}


def _counter(value):
    return value if type(value) is int and 0 <= value < 2**63 else None


def _label(value, pattern):
    return value if isinstance(value, str) and re.fullmatch(pattern, value) else None


def _node_receipt(opener, base):
    status, beacon = _get_json(opener, base + "/.well-known/chimera.json")
    stats_status, response = _get_json(opener, base + "/v1/egress/stats") if beacon is not None else (None, None)
    b = _dict(beacon)
    stats = _dict(_dict(response).get("egress"))
    l7 = _dict(stats.get("l7_cooperative"))
    genesis = _dict(b.get("genesis"))
    runtime = b.get("runtime_source_dir")
    release = (runtime.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
               if isinstance(runtime, str) else None)
    metabolism = audit_cartridge_metabolism(b, egress_stats=stats)
    return {
        "ok": status == 200 and b.get("ok") is True,
        "status": status,
        "node_name": _label(b.get("node_name"), r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}"),
        "version": _label(b.get("version"), r"[0-9]+(?:\.[0-9]+){1,3}"),
        "release_epoch_label": _label(release, r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}"),
        "pid": _counter(b.get("pid")),
        "metabolism": {key: value for key, value in metabolism.items() if not isinstance(value, list)},
        # Keep only bounded cartridge identifiers, never endpoints or raw metrics.
        "zero_sample_names": [name for name in metabolism["zero_samples"][:128]
                              if _label(name, r"[A-Za-z][A-Za-z0-9_]{0,63}")],
        "egress_summary": {
            "status": stats_status,
            "counters": {key: _counter(stats.get(key)) for key in _EGRESS_COUNTERS},
            "l7_cooperative": {key: _counter(l7.get(key)) for key in _L7_COUNTERS} if l7 else None,
        },
        # GET /v1/genesis/status may finalize a pending canary and persist state.
        "genesis_beacon": {
            "protocol": _counter(genesis.get("protocol")),
            "loaded": genesis.get("loaded") if type(genesis.get("loaded")) is bool else None,
            "status_queried": False, "peer_count": None, "peer_routes": None, "proposals": None,
            "reason": "omitted_to_avoid_genesis_status_write_side_effects",
        },
    }


def _sidecars(path):
    return tuple(path.with_name(path.name + suffix) for suffix in ("-wal", "-shm", "-journal"))


def _check_output_path(parser, dest, protected):
    if dest is None:
        return
    try:
        resolved = dest.resolve()
        if any(resolved == item.resolve() or (dest.exists() and item.exists() and dest.samefile(item))
               for item in protected):
            parser.error("output must not target an Akashic database, sidecar, or backup")
    except OSError:
        parser.error("output path could not be validated")


def _connect(path, *, mode="ro"):
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode={mode}", uri=True, timeout=1.0)


def _quick_check(db):
    if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
        raise sqlite3.DatabaseError("quick_check failed")


def _verified_backup(source, dest):
    # Do not replace an existing file (including backups or a hard link to the source).
    if any(path.exists() or path.is_symlink() for path in _sidecars(dest)):
        raise FileExistsError("backup has sidecars")
    deadline = time.monotonic() + 30

    def progress(_status, _remaining, _total):
        if time.monotonic() >= deadline:
            raise TimeoutError("backup deadline exceeded")

    with dest.open("xb"):
        pass
    with closing(_connect(source)) as before, closing(_connect(dest, mode="rw")) as backup:
        before.backup(backup, pages=128, progress=progress, sleep=0.05)
        if backup.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
            raise sqlite3.DatabaseError("backup is not self-contained")
        _quick_check(backup)


def _offline_apply(db_path, dest, record):
    record["backup_verified"] = False
    record["apply_committed"] = False
    stage = "backup"
    try:
        _verified_backup(db_path, dest)
        record["backup_verified"] = True
        stage = "detox"
        record["akashic"] = migrate_canonical_repos_and_detox(db_path, dry_run=False)
        record["apply_committed"] = True
        stage = "checkpoint"
        checkpoint = safe_wal_checkpoint([db_path], dry_run=False)[0]
        record["checkpoint"] = {k: v for k, v in checkpoint.items() if k != "path"}
        stage = "postcheck"
        with closing(_connect(db_path)) as after:
            _quick_check(after)
        record["post_check"] = "ok"
        record["ok"] = record["checkpoint"]["ok"]
    except (OSError, sqlite3.Error, ValueError) as exc:
        record.update(ok=False, failed_stage=stage, error_type=type(exc).__name__)


def _write_receipt(dest, record):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=dest.parent,
                                     prefix=f".{dest.name}.", suffix=".tmp", delete=False) as stream:
        tmp = Path(stream.name)
        try:
            json.dump(record, stream, indent=2, ensure_ascii=True, allow_nan=False)
            stream.write("\n")
        except BaseException:
            stream.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def _compare_samples(nodes, prior, observed):
    """Two observations can trigger review. They cannot establish continuous inactivity."""
    if prior.get("schema") != "chimera.evolution.audit.v1" or prior.get("live_observation") is not True:
        raise ValueError("expected an earlier live audit")
    elapsed = (observed - datetime.fromisoformat(prior["observed_at"])).total_seconds()
    if elapsed <= 0:
        raise ValueError("expected an earlier observation")
    result = {}
    for tag, node in nodes.items():
        previous = _dict(_dict(prior.get("nodes")).get(tag))
        comparable = (node["ok"] and previous.get("ok") is True and node["node_name"]
                      and node["node_name"] == previous.get("node_name")
                      and isinstance(previous.get("zero_sample_names"), list))
        names = previous.get("zero_sample_names") if comparable else []
        both = [name for name in node["zero_sample_names"] if name in names]
        result[tag] = dict(comparable=bool(comparable), zero_in_both=both,
                           review_after_30_days=both if elapsed >= 30 * 86400 else [])
    return dict(days=round(elapsed / 86400, 3), nodes=result, auto_quarantine=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="read-only audit (default)")
    mode.add_argument("--apply-detox", action="store_true", help="offline maintenance only")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--repo", type=Path, help="Scope read-only capsule and trajectory counts")
    parser.add_argument("--previous-live", type=Path, help="Compare two live observations for manual review")
    parser.add_argument("--i-confirm-daemon-upgrade", action="store_true",
                        help="attest the writer is stopped and any next runtime has the upgraded reader")
    for flag in ("akashic-db", "json-out", "backup-out"):
        parser.add_argument("--" + flag, type=Path)
    for flag in ("sqlite-roots", "staging-roots", "trajectory-paths"):
        parser.add_argument("--" + flag, type=Path, action="append")
    args = parser.parse_args(argv)
    if args.repo and (args.apply_detox or not args.repo.is_dir()):
        parser.error("--repo requires an existing directory and a read-only audit")
    if args.previous_live and (not args.live or args.apply_detox):
        parser.error("--previous-live requires a read-only --live audit")
    if args.apply_detox and (args.live or not args.i_confirm_daemon_upgrade
                             or args.akashic_db is None or not args.akashic_db.is_file()):
        parser.error("apply requires an explicit existing --akashic-db, --i-confirm-daemon-upgrade, and no --live")
    if args.backup_out is not None and not args.apply_detox:
        parser.error("--backup-out requires --apply-detox")

    db_path = args.akashic_db if args.akashic_db is not None else _default_db_path()
    default_db = Path.home() / ".chimera" / "omega_akashic.sqlite"
    protected = (db_path, *_sidecars(db_path), default_db, *_sidecars(default_db))
    observed = datetime.now(timezone.utc)
    record = {"schema": "chimera.evolution.audit.v1", "observed_at": observed.isoformat(),
              "dry_run": not args.apply_detox, "live_observation": args.live}
    if args.apply_detox:
        suffix = observed.strftime("%Y%m%dT%H%M%S%fZ")
        dest = args.backup_out or db_path.with_name(f"{db_path.stem}.pre-detox-{suffix}.sqlite")
        _check_output_path(parser, dest, protected)
        _check_output_path(parser, args.json_out, (*protected, dest, *_sidecars(dest)))
        _offline_apply(db_path, dest, record)
    else:
        _check_output_path(parser, args.json_out, protected)
        home = Path.home() / ".chimera"
        paths = args.trajectory_paths
        if paths is None:
            default_traj = home / "cerebellum" / "verified_trajectories.jsonl"
            paths = [default_traj] if args.live and default_traj.is_file() else []
        nodes = {}
        if args.live:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
            nodes = {tag: _node_receipt(opener, base) for tag, base in _NODES.items()}
        db_exists = db_path.is_file()
        # SQLite's read-only WAL fallback can create sidecars if they do not already exist.
        missing_wal_sidecars = (db_exists
                                and safe_wal_checkpoint([db_path], dry_run=True)[0]["status"] == "would_checkpoint"
                                and not all(path.is_file() for path in _sidecars(db_path)[:2]))
        if args.previous_live:
            try:
                with args.previous_live.open("rb") as stream:
                    raw = stream.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise ValueError("audit too large")
                record["comparison"] = _compare_samples(nodes, _dict(json.loads(raw)), observed)
            except (KeyError, OSError, TypeError, ValueError, RecursionError):
                parser.error("invalid --previous-live audit")
        rem = run_rem_cycle(trajectory_paths=paths, repo=str(args.repo.resolve()) if args.repo else None,
                            akashic_db_path=db_path if db_exists and not missing_wal_sidecars else None)
        if missing_wal_sidecars:
            rem.update(ok=False, akashic={"ok": False, "dry_run": True, "db_exists": True,
                                          "error": "read_only_wal_sidecars_missing"})
        record.update(ok=rem["ok"] and all(node["ok"] for node in nodes.values()), nodes=nodes, rem=rem,
                      sqlite=audit_sqlite_sprawl(args.sqlite_roots or ([home] if args.live else []),
                                                staging_roots=args.staging_roots or [], include_paths=False))
    if args.json_out is not None:
        try:
            _write_receipt(args.json_out, record)
        except OSError:
            record.update(ok=False, receipt_error="json_output_unavailable")
    print(json.dumps(record, separators=(",", ":"), ensure_ascii=True, allow_nan=False))
    return 0 if record["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
