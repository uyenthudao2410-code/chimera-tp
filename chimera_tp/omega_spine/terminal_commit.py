"""Validate a final-response patch and optionally verify it in a private worktree.

Drafts live in the supplied StreamableMcpServer, not on disk. Resume using the
same server instance. Only the caller can select a verifier: a patch is data,
never verification policy. Use verification only with vetted source and an
operator-owned disposable worktree. This module does not sandbox untrusted code.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from pathlib import Path, PureWindowsPath
from typing import Any

BEGIN_MARKER = "<<<TERMINAL_COMMIT_JSON_BEGIN>>>"
END_MARKER = "<<<TERMINAL_COMMIT_JSON_END>>>"
MAX_PAYLOAD_BYTES = 256_000
MAX_REPAIR_HANDOFF_BYTES = 2_000
ALLOWED_TOP_KEYS = frozenset({"edits", "resume_draft_id"})
ALLOWED_EDIT_KEYS = frozenset({"path", "content", "old", "new", "start_line", "end_line", "anchor_first_line"})
_MAX_SOURCE_BYTES = 8 * 1024 * 1024
_MAX_ARTIFACT_BYTES = 1024 * 1024
_FAILURE_LINE = re.compile(r"SyntaxError|AssertionError|TypeError|Error:|\bFAIL(?:ED)?\b|\bfailed\b|caught.*false", re.I)


def _read_text(path: Path, limit: int) -> str:
    with path.open("rb") as src:
        data = src.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{path.name} exceeds {limit} bytes")
    return data.decode("utf-8")


def _strict_json(text: str) -> Any:
    def object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("Duplicate JSON key")
            obj[key] = value
        return obj

    def reject_constant(_: str) -> None:
        raise ValueError("Non-finite JSON constant")

    return json.loads(text, object_pairs_hook=object_pairs, parse_constant=reject_constant)


def extract_terminal_commit_text(source: str | Path) -> str:
    """Accept literal response text or a trace; never interpret a string as a path."""
    is_trace = isinstance(source, Path) and source.suffix.lower() == ".ndjson"
    raw = _read_text(source, _MAX_SOURCE_BYTES) if isinstance(source, Path) else source
    if len(raw.encode("utf-8")) > _MAX_SOURCE_BYTES:
        raise ValueError("Terminal response exceeds input limit")
    if not is_trace and not raw.lstrip().startswith("{"):
        return raw
    response = None
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(event, dict) and event.get("event") == "result":
            result = event.get("result")
            if isinstance(result, dict) and isinstance(result.get("response"), str):
                response = result["response"]
    if response is not None:
        return response
    if is_trace:
        raise ValueError("NDJSON has no final result response")
    return raw


def _confined_file(repo: Path, raw: Any) -> tuple[str, Path]:
    if not isinstance(raw, str) or not raw or raw != raw.strip():
        raise ValueError("Edit or artifact path must be a nonempty relative path")
    rel = raw.replace("\\", "/")
    if rel.startswith("./"):
        rel = rel[2:]
    parts = rel.split("/")
    if any(p in {"", ".", ".."} or p.casefold() == ".git" or p[-1:] in {" ", "."}
           or any(c in '<>:"|?*' or ord(c) < 32 for c in p) or PureWindowsPath(p).is_reserved()
           for p in parts):
        raise ValueError(f"Forbidden relative path: {raw[:200]!r}")
    target = repo
    for idx, part in enumerate(parts):
        target = target / part
        try:
            info = target.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Symlink or reparse point not allowed: {rel}")
        if idx == len(parts) - 1:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                raise ValueError(f"Path must be an ordinary, non-hardlinked file: {rel}")
        elif not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Non-directory path component: {rel}")
    actual = target.resolve().relative_to(repo).as_posix()
    if os.path.normcase(actual) != os.path.normcase(rel):
        raise ValueError(f"Not a canonical repository path: {rel}")
    return actual, target


def _patterns(values: Iterable[str] | None) -> tuple[str, ...]:
    return tuple(os.path.normcase(v.replace("\\", "/").removeprefix("./")) for v in (values or ()))


def _validated_edits(
    repo: Path, edits: Any, allow: tuple[str, ...] | None, deny: tuple[str, ...], max_edits: int,
) -> list[dict[str, Any]]:
    if not isinstance(edits, list) or not 1 <= len(edits) <= max_edits:
        raise ValueError(f"Expected between 1 and {max_edits} edits")
    validated = []
    for edit in edits:
        if not isinstance(edit, dict) or edit.keys() - ALLOWED_EDIT_KEYS:
            raise ValueError("Edit contains unsupported fields")
        rel, _ = _confined_file(repo, edit.get("path"))
        key = os.path.normcase(rel)
        if (allow is not None and not any(fnmatch.fnmatchcase(key, p) for p in allow)) or any(
            fnmatch.fnmatchcase(key, p) for p in deny
        ):
            raise ValueError(f"Path outside edit policy: {rel}")
        mode = edit.keys() - {"path"}
        if mode == {"content"}:
            valid = isinstance(edit["content"], str)
        elif mode == {"old", "new"}:
            valid = isinstance(edit["old"], str) and bool(edit["old"]) and isinstance(edit["new"], str)
        else:
            start, end = edit.get("start_line"), edit.get("end_line", edit.get("start_line"))
            valid = (
                {"start_line", "new"} <= mode <= {"start_line", "end_line", "anchor_first_line", "new"}
                and type(start) is int and type(end) is int and 1 <= start <= end
                and isinstance(edit["new"], str)
                and ("anchor_first_line" not in edit or isinstance(edit["anchor_first_line"], str))
            )
        if not valid:
            raise ValueError(f"Expected a single valid edit mode for {rel}")
        # The JSON decoder can accept a lone \uD800 escape, but the patch writer cannot.
        for value in edit.values():
            if isinstance(value, str):
                value.encode("utf-8")
        validated.append({**edit, "path": rel})
    return validated


def parse_and_validate_terminal_commit(
    response_text: str, repo_root: Path, *, allowlist: Iterable[str] | None = None,
    denylist: Iterable[str] | None = None, max_edits: int = 32,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if response_text.count(BEGIN_MARKER) != 1 or response_text.count(END_MARKER) != 1:
        raise ValueError("Expected exactly one terminal-commit marker pair")
    start = response_text.index(BEGIN_MARKER) + len(BEGIN_MARKER)
    end = response_text.index(END_MARKER)
    if end < start:
        raise ValueError("Terminal-commit markers are out of order")
    block = response_text[start:end]
    size = len(block.encode("utf-8"))
    if size > MAX_PAYLOAD_BYTES:
        raise ValueError(f"Terminal patch exceeds {MAX_PAYLOAD_BYTES} bytes")
    payload = _strict_json(block)
    if not isinstance(payload, dict) or payload.keys() - ALLOWED_TOP_KEYS:
        raise ValueError("Terminal payload must be an object with only edits and optional resume_draft_id")
    draft_id = payload.get("resume_draft_id")
    if draft_id is not None and (not isinstance(draft_id, str) or not draft_id.strip()
                                 or len(draft_id) > 128 or not draft_id.isascii()):
        raise ValueError("Invalid resume_draft_id")
    edits = _validated_edits(Path(repo_root).resolve(), payload.get("edits"),
                             None if allowlist is None else _patterns(allowlist), _patterns(denylist), max_edits)
    return {"payloadBytes": size, "editCount": len(edits), "paths": sorted({e["path"] for e in edits}),
            "resumeDraftId": draft_id.strip() if draft_id else None}, edits


def _artifact_report(path: Path) -> dict[str, Any]:
    doc = _strict_json(_read_text(path, _MAX_ARTIFACT_BYTES))
    if not isinstance(doc, dict):
        raise ValueError(f"{path.name} is not a JSON report object")
    return doc


def extract_structured_failure_context(
    stdout: str, stderr: str, *, repo_root: Path | None = None, artifact_rel_paths: tuple[str, ...] = (),
) -> str:
    reports = []
    if repo_root is not None:
        for rel in artifact_rel_paths:
            try:
                _, target = _confined_file(repo_root.resolve(), rel)
                reports.append(_artifact_report(target))
            except (OSError, ValueError, RecursionError):
                continue
    try:
        reports.append(_strict_json(stdout))
    except (ValueError, RecursionError):
        pass
    lines: list[str] = []

    def failures(value: Any, label: str, depth: int = 0) -> None:
        if depth >= 8 or len(lines) >= 12:
            return
        if isinstance(value, dict):
            for flag in ("caught", "passed", "pass", "allPassed", "ok"):
                if value.get(flag) is False:
                    hint = {k: value[k] for k in ("id", "exitCode", "verdict", "speedup", "command") if k in value}
                    lines.append(f"{value.get('id') or label}: {flag}=false {json.dumps(hint, ensure_ascii=True)}"[:300])
                    break
            for k, v in value.items():
                if isinstance(v, (dict, list)):
                    failures(v, str(k) if not k.isdigit() else label, depth + 1)
        elif isinstance(value, list):
            for item in value:
                failures(item, label, depth + 1)

    for report in reports:
        failures(report, "report")
    for line in (stderr[-8192:] + "\n" + stdout[-8192:]).splitlines():
        if _FAILURE_LINE.search(line):
            lines.append(line.strip()[:300])
    return "\n".join(dict.fromkeys(lines))[:3000] if lines else (stderr + "\n" + stdout).strip()[-1200:]


def make_compact_repair_handoff(
    stage: str, error_summary: str, *, draft_id: str | None = None, failed_files: Iterable[str] = (),
    staged_valid_files: Iterable[str] = (), rolled_back: bool = False, details: str = "",
    max_bytes: int = MAX_REPAIR_HANDOFF_BYTES,
) -> dict[str, Any]:
    failed, staged = sorted(set(failed_files)), sorted(set(staged_valid_files))
    handoff: dict[str, Any] = {
        "stage": stage, "draftId": draft_id, "failedFiles": failed[:], "failedFileCount": len(failed),
        "stagedValidFiles": staged[:], "stagedValidCount": len(staged), "rolledBack": rolled_back,
        "error": error_summary[:2000], "details": details[:4000],
    }

    def fits() -> bool:
        return len(json.dumps(handoff, ensure_ascii=False).encode("utf-8", "replace")) <= max_bytes

    def trim_text(field: str) -> None:
        if fits():
            return
        text = handoff[field]
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            handoff[field] = text[:mid]
            if fits():
                lo = mid
            else:
                hi = mid - 1
        handoff[field] = text[:lo]

    trim_text("details")
    for key in ("stagedValidFiles",):
        while handoff[key] and not fits():
            handoff[key].pop()
    trim_text("error")
    # With pathological input keep the field and count, and list only paths that fit.
    while handoff["failedFiles"] and not fits():
        handoff["failedFiles"].pop()
    if not fits():
        raise ValueError("Handoff byte limit cannot fit required metadata")
    return handoff


def run_constrained_verify(
    cmd: list[str], cwd: Path, *, work_home: Path, work_tmp: Path, extra_path_dirs: tuple[str, ...] = (),
    timeout_s: float = 180.0, cpu_seconds: int = 180, fsize_mib: int = 64, nofile: int = 256,
) -> dict[str, Any]:
    """Run an operator-approved command with a stripped environment and resource limits.

    This is not an OS sandbox. Code still has the calling user's filesystem and
    network rights; the workspace and its tests must be vetted. POSIX applies
    CPU/file/descriptor limits; Windows applies a wall timeout only.
    """
    if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) and "\0" not in x for x in cmd) or not cmd[0]:
        raise ValueError("Verification command must be a nonempty argv list")
    work_home, work_tmp = work_home.resolve(), work_tmp.resolve()
    work_home.mkdir(parents=True, exist_ok=True)
    work_tmp.mkdir(parents=True, exist_ok=True)
    search_path = os.pathsep.join((*extra_path_dirs, os.environ.get("PATH", os.defpath)))
    env = {
        "PATH": search_path, "HOME": str(work_home), "TMPDIR": str(work_tmp),
        "NODE_NO_WARNINGS": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
        "TQUOTA_ADMIN_URL": "http://127.0.0.1:1", "CHIMERA_AKASHIC_DB": str(work_home / "akashic.sqlite3"),
    }
    if os.name == "nt":
        env.update({k: os.environ[k] for k in ("SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR") if k in os.environ})
        env.update(USERPROFILE=str(work_home), TEMP=str(work_tmp), TMP=str(work_tmp),
                   APPDATA=str(work_home), LOCALAPPDATA=str(work_home))
    else:
        env.update(LANG="C.UTF-8", LC_ALL="C.UTF-8")
    executable = shutil.which(cmd[0], path=search_path)
    if executable is None:
        return {"exitCode": 127, "stdout": "", "stderr": f"Verifier not found: {cmd[0]}", "timedOut": False}
    argv = [os.path.abspath(executable), *cmd[1:]]
    if os.name == "posix":
        # Apply limits in a fresh child, not a preexec_fn in a threaded process.
        limiter = (
            "import os,resource,sys\n"
            "for key, cap in zip((resource.RLIMIT_CPU, resource.RLIMIT_FSIZE, resource.RLIMIT_NOFILE), map(int, sys.argv[1:4])):\n"
            "    _, hard = resource.getrlimit(key)\n"
            "    cap = cap if hard == resource.RLIM_INFINITY else min(cap, hard)\n"
            "    resource.setrlimit(key, (cap, cap))\n"
            "os.execv(sys.argv[4], sys.argv[4:])\n"
        )
        argv = [sys.executable, "-I", "-c", limiter, str(cpu_seconds), str(fsize_mib * 1024 * 1024), str(nofile), *argv]

    def tail(file: Any) -> str:
        file.seek(max(0, file.tell() - 65536))
        return file.read().decode("utf-8", "replace")

    with tempfile.TemporaryFile(dir=work_tmp) as out, tempfile.TemporaryFile(dir=work_tmp) as err:
        try:
            result = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                    timeout=timeout_s, check=False)
            return {"exitCode": result.returncode, "stdout": tail(out), "stderr": tail(err), "timedOut": False}
        except subprocess.TimeoutExpired:
            return {"exitCode": 124, "stdout": tail(out), "stderr": tail(err) + "\nVerifier timed out", "timedOut": True}
        except OSError as exc:
            return {"exitCode": 127, "stdout": tail(out), "stderr": str(exc), "timedOut": False}


def apply_terminal_commit(
    repo_root: str | Path, source: str | Path, *, server: Any = None,
    allowlist: Iterable[str] | None = None, denylist: Iterable[str] | None = None,
    verify_cmd: list[str] | None = None, verify_fn: Callable[[Path], dict[str, Any]] | None = None,
    artifact_rel_paths: tuple[str, ...] = (), work_root: str | Path | None = None,
    extra_path_dirs: tuple[str, ...] = (), dry_run: bool = False, rollback_on_verify_fail: bool = True,
    retain_draft_on_verify_fail: bool = True, timeout_s: float = 180.0,
    conversation_id: str = "terminal-commit",
) -> dict[str, Any]:
    from .streamable_mcp import StreamableMcpServer, _atomic_write_bytes, canonical_file_key

    def rejected(stage: str, error: str, *, patch: dict[str, Any] | None = None) -> dict[str, Any]:
        patch = patch or {}
        diags = patch.get("errors", ())
        return {"allPassed": False, "atomicPatch": patch, "rolledBack": bool(patch.get("rolled_back")),
                "repairHandoff": make_compact_repair_handoff(
                    stage, error, draft_id=patch.get("draft_id"), rolled_back=bool(patch.get("rolled_back")),
                    failed_files=(e["path"] for e in patch.get("failed_edits", ()) if "path" in e),
                    staged_valid_files=patch.get("staged_valid_files", ()),
                    details="\n".join(f"{d.get('file')}:{d.get('line')} {d.get('code')}: {d.get('message')}" for d in diags),
                )}

    # Capture only explicit verification transactions; the patch primitive takes
    # its own in-RAM snapshots for syntax checks and write failure rollback.
    should_verify = not dry_run and (verify_cmd is not None or verify_fn is not None)
    try:
        repo = Path(repo_root).resolve(strict=True)
        if not repo.is_dir():
            raise ValueError("Repository root is not a directory")
        if verify_cmd is not None and verify_fn is not None:
            raise ValueError("Choose either verify_cmd or verify_fn")
        if artifact_rel_paths and not dry_run and not should_verify:
            raise ValueError("Artifacts require an explicit verifier")
        allowlist = tuple(allowlist) if allowlist is not None else None
        denylist = tuple(denylist or ())
        meta, edits = parse_and_validate_terminal_commit(extract_terminal_commit_text(source), repo,
                                                         allowlist=allowlist, denylist=denylist)
        if server is None:
            server = StreamableMcpServer()
        effective = set(meta["paths"])
        draft_id = meta["resumeDraftId"]
        if draft_id:
            draft = server._get_patch_draft(draft_id)
            if draft is None:
                return rejected("draft_resume", "Draft not found or expired")
            if draft.get("repo") != server._norm_repo_scope(repo) or draft.get("conversation_id") != conversation_id:
                return rejected("draft_resume", "Draft repo or conversation scope mismatch")
            carried = _validated_edits(repo, draft.get("edits"), None if allowlist is None else _patterns(allowlist),
                                       _patterns(denylist), 32)
            effective.update(e["path"] for e in carried)
        if len(effective) > 32:
            raise ValueError("Too many effective edit paths")
        before: dict[str, bytes | None] = {}
        artifact_before: dict[str, bytes | None] = {}
        artifact_times: dict[str, int | None] = {}
        if should_verify:
            for rel in sorted(effective):
                _, path = _confined_file(repo, rel)
                before[rel] = path.read_bytes() if path.is_file() else None
            for raw in artifact_rel_paths:
                rel, path = _confined_file(repo, raw)
                if rel in effective:
                    raise ValueError("A patch target cannot also be its verifier artifact")
                if path.is_file():
                    # Bound the backup as well as the subsequent JSON read.
                    artifact_before[rel] = _read_text(path, _MAX_ARTIFACT_BYTES).encode("utf-8")
                    artifact_times[rel] = path.stat().st_mtime_ns
                else:
                    artifact_before[rel] = artifact_times[rel] = None
            if verify_cmd is not None and work_root is not None:
                Path(work_root).mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        return rejected("payload_validation", str(exc))

    patch_args = {"repo": str(repo), "conversation_id": conversation_id, "dry_run": dry_run,
                  "auto_verify": False, "_skip_chrono_precog": True}
    if draft_id:
        patch_args.update(resume_draft_id=draft_id, override_edits=edits)
    else:
        patch_args["edits"] = edits
    try:
        patch = server._tool_atomic_patch(patch_args)
    except (OSError, ValueError) as exc:
        return rejected("atomic_patch", str(exc))
    if not patch.get("ok"):
        return rejected(str(patch.get("stage") or "atomic_patch"), str(patch.get("error") or "Patch rejected"), patch=patch)
    report = {"allPassed": True, "payload": meta, "atomicPatch": patch, "rolledBack": False, "verify": None}
    if not should_verify:
        return report

    committed_edits = []
    written = patch["written"]
    artifact_issues: list[str] = []
    try:
        for rel in written:
            _, path = _confined_file(repo, rel)
            committed_edits.append({"path": rel, "content": path.read_bytes().decode("utf-8")})
        if verify_fn is not None:
            verify = verify_fn(repo)
        else:
            with tempfile.TemporaryDirectory(prefix="terminal-verify-", dir=work_root) as tmp:
                work = Path(tmp)
                assert verify_cmd is not None
                verify = run_constrained_verify(verify_cmd, repo, work_home=work / "home", work_tmp=work / "tmp",
                                                extra_path_dirs=extra_path_dirs, timeout_s=timeout_s)
        if not isinstance(verify, dict) or type(verify.get("exitCode")) is not int:
            raise ValueError("Verifier must report an integer exitCode")
    except Exception as exc:
        verify = {"exitCode": 1, "stdout": "", "stderr": f"Verifier error: {exc}"}
    for rel, prev_time in artifact_times.items():
        try:
            _, target = _confined_file(repo, rel)
            doc = _artifact_report(target)
            if doc.get("allPassed", doc.get("ok")) is not True:
                artifact_issues.append(f"Verifier artifact did not report a pass: {rel}")
            elif prev_time == target.stat().st_mtime_ns and artifact_before[rel] == target.read_bytes():
                artifact_issues.append(f"Verifier artifact was not refreshed: {rel}")
        except (OSError, ValueError, RecursionError):
            artifact_issues.append(f"Missing or invalid verifier artifact: {rel}")
    report["verify"] = {**verify, "artifactIssues": artifact_issues}
    if verify["exitCode"] == 0 and verify.get("ok", True) is not False and not artifact_issues:
        return report

    report["allPassed"] = False
    details = extract_structured_failure_context(str(verify.get("stdout", "")), str(verify.get("stderr", "")),
                                                 repo_root=repo, artifact_rel_paths=tuple(artifact_before))
    retained = None
    restore_errors: list[str] = []
    if rollback_on_verify_fail:
        # Rollback only declared files/artifacts, never arbitrary verifier side effects.
        for rel, saved in {**before, **artifact_before}.items():
            try:
                _, path = _confined_file(repo, rel)
                if saved is None:
                    path.unlink(missing_ok=True)
                elif not path.is_file() or path.read_bytes() != saved:
                    _atomic_write_bytes(path, saved)
                server.read_dedup.invalidate_path(canonical_file_key(path))
            except (OSError, ValueError) as exc:
                restore_errors.append(f"{rel}: {exc}")
        server.iron_cage.singleflight.invalidate()
        report["rolledBack"] = not restore_errors
        if retain_draft_on_verify_fail and report["rolledBack"] and len(committed_edits) == len(written) and hasattr(server, "_store_patch_draft"):
            fingerprints = {rel: {"exists": b is not None, "sha256": hashlib.sha256(b).hexdigest() if b is not None else ""}
                            for rel, b in before.items()}
            retained, skipped = server._store_patch_draft(
                repo=repo, cid=conversation_id, edits=committed_edits, orig_fingerprints=fingerprints,
                staged_valid_files=sorted(written), failed_paths=[],
                draft_meta={"primary_stage": "candidate_verify", "verify_exit_code": verify["exitCode"]},
            )
            if skipped:
                report["verifyDraftSkipped"] = skipped
    report.update(verifyDraftId=retained, rollbackErrors=restore_errors,
                  repairHandoff=make_compact_repair_handoff(
                      "candidate_verify", f"Verifier exit {verify['exitCode']}; {len(artifact_issues)} artifact issue(s)",
                      draft_id=retained, staged_valid_files=written, rolled_back=report["rolledBack"],
                      details="\n".join([*restore_errors, *artifact_issues, details]),
                  ))
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--response-file", required=True, type=Path)
    parser.add_argument("--allowlist", action="append", help="Repeatable comma-separated path patterns")
    parser.add_argument("--denylist", action="append", help="Repeatable comma-separated path patterns")
    parser.add_argument("--verify-cmd", help="Operator-approved argv as a JSON array; vetted worktrees only")
    parser.add_argument("--artifact", action="append", default=[])
    parser.add_argument("--work-root", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-rollback", action="store_true")
    parser.add_argument("--report-out", type=Path)
    args = parser.parse_args()
    cmd = None
    if args.verify_cmd is not None:
        try:
            cmd = _strict_json(args.verify_cmd)
            if not isinstance(cmd, list) or not cmd or not all(isinstance(arg, str) for arg in cmd):
                raise ValueError("must be a JSON array of strings")
        except (ValueError, RecursionError) as exc:
            parser.error(f"Invalid --verify-cmd: {exc}")

    def split_patterns(entries: list[str] | None) -> list[str] | None:
        return None if entries is None else [p.strip() for entry in entries for p in entry.split(",") if p.strip()]

    result = apply_terminal_commit(args.repo, args.response_file, allowlist=split_patterns(args.allowlist),
                                   denylist=split_patterns(args.denylist), verify_cmd=cmd,
                                   artifact_rel_paths=tuple(args.artifact), work_root=args.work_root,
                                   dry_run=args.dry_run, rollback_on_verify_fail=not args.no_rollback)
    output = json.dumps(result, ensure_ascii=True, indent=2) + "\n"
    if args.report_out:
        args.report_out.write_text(output, encoding="utf-8")
    print(output, end="")
    if result["allPassed"]:
        return 0
    return {"payload_validation": 2, "candidate_verify": 4}.get(result["repairHandoff"]["stage"], 3)


if __name__ == "__main__":
    sys.exit(main())
