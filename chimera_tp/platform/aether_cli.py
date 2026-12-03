"""User-invoked Aether tools. Each command acts only on its selected inputs."""

import argparse
import json
from pathlib import Path


def _new_file(path, data):
    with path.open("xb") as out:
        out.write(data)
    return {"output": str(path), "bytes": len(data)}


def _revision(a):
    from .file_revisions import FileRevisions
    repo = FileRevisions(a.state / "revisions.sqlite")
    if a.action == "capture":
        return repo.capture(a.file)
    if a.action == "history":
        return repo.history(a.file)
    if a.action == "watch":
        return repo.watch(a.file, a.seconds)
    if a.action == "warm":
        return repo.prewarm(a.file, a.budget)
    if a.action == "export":
        return repo.export(a.id, a.output, a.base, force_delta=a.force_delta)
    if a.action == "receive":
        return repo.receive(a.file)
    return repo.restore(a.id, a.output)


def _workspace(a):
    from .agent_workspace import open_workspace, read_workspace, workspace_manifest
    if a.action == "save":
        data = workspace_manifest(a.file, a.url, a.terminal)
        return _new_file(a.manifest, json.dumps(data, ensure_ascii=False, indent=2).encode())
    result = read_workspace(a.manifest)
    if a.apply:
        open_workspace(result)
    return {"opened": a.apply, "workspace": result}


def _capsule(a):
    import sqlite3
    import zipfile

    from . import workspace_capsule
    from .file_revisions import FileRevisions

    try:
        if a.action == "verify":
            result = workspace_capsule.verify(a.archive, a.id, a.directory)
            return {**result, "exit_code": 0 if result["ok"] else 1}
        store = FileRevisions(a.state / "revisions.sqlite")
        if a.action == "capture":
            return workspace_capsule.capture(store, a.root, a.graph, a.archive)
        return workspace_capsule.restore(store, a.archive, a.id, a.directory)
    except (ValueError, OSError, KeyError, sqlite3.DatabaseError, zipfile.BadZipFile) as error:
        return {"ok": False, "error": str(error), "exit_code": 1}


def _lease(a):
    from .agent_workspace import run_leased
    cmd = a.argv[1:] if a.argv[:1] == ["--"] else a.argv
    code = run_leased(a.repo, a.file, cmd, a.isolate_at)
    return {"exit_code": code}


def _reuse(a):
    from .result_reuse import ResultReuse
    cache = ResultReuse(a.state / "results.sqlite")
    context = json.loads(a.context.read_text(encoding="utf-8-sig"))
    if a.action == "put":
        return cache.put(context, a.question, a.file.read_bytes(), a.ttl)
    if a.action == "suggest":
        return {"questions": cache.suggest(context, a.question)}
    result = cache.get(context, a.question)
    return {"hit": False} if result is None else {"hit": True, **_new_file(a.output, result)}


def _frame(a):
    from . import frame_notes
    db = a.state / "frames.sqlite"
    if a.action == "record":
        return frame_notes.record(db, a.file, a.screen, a.ocr_peer)
    if a.action == "find":
        return frame_notes.search(db, a.query)
    return frame_notes.replay(db, a.id, a.output)


def _recall(a):
    from . import source_recall

    db = a.state / "recall.sqlite"
    try:
        if a.action == "save":
            return source_recall.save(db, file=a.file, url=a.url, text=a.text, context=a.context,
                                      locator=a.locator, page=a.page, line=a.line, scope=a.scope,
                                      quote_text=a.quote)
        if a.action == "find":
            return source_recall.find(db, a.query, scope=a.scope, limit=a.limit)
        if a.action == "show":
            return source_recall.show(db, a.id, scope=a.scope)
        from .recall_open import open_source
        return open_source(db, a.id, scope=a.scope)
    except (ValueError, OSError, LookupError) as exc:
        return {"error": str(exc), "exit_code": 2}


def _parcel(a):
    from . import clipboard_parcel as parcels
    if a.action == "key":
        parcels.create_key(a.key)
        return {"key_file": str(a.key)}
    if a.action == "get":
        payload = parcels.receive(a.peer, a.id, a.key.read_bytes())
        if a.format:
            payload = parcels.convert_table(payload, a.format)
        return _new_file(a.output, payload)
    payload = a.file.read_bytes() if a.file else parcels.read_clipboard_text()
    if a.action == "convert":
        return _new_file(a.output, parcels.convert_table(payload, a.format))
    return {"id": parcels.send(a.peer, payload, a.key.read_bytes(), a.ttl), "ttl_seconds": a.ttl}


def _admission(a):
    from .work_admission import plan, run_batch
    policy = json.loads(a.guard_policy.read_text(encoding="utf-8-sig")) if a.guard_policy else {}
    if not isinstance(policy, dict):
        raise ValueError("guard policy must be a JSON object")
    result = plan(a.state / "admission.sqlite", a.observe_seconds, policy=policy)
    if a.run or a.feature == "batch":
        result["job"] = run_batch(result, a.repo, a.remote_root, policy=policy)
    return result


def _colab(a):
    from .colab_on_peer import headless
    return headless(a.profile, a.peer_script, a.run)


def _bond(a):
    from ..hyper_wire import ImmortalMultiPathReceiver, ImmortalMultiPathSender
    import hashlib
    import random
    data = random.Random(27).randbytes(128 * 1024)
    rx = ImmortalMultiPathReceiver([("127.0.0.1", 0), ("127.0.0.1", 0)], gen_k=32).start()
    try:
        rep = ImmortalMultiPathSender(rx.addrs, gen_k=32, source_ips=a.source).send_stream(
            data, stream_id=27, chaos_kill_lane=0 if a.cut else None, chaos_kill_after_gens=1, timeout_s=12)
        received, _ = rx.wait_stream_stats(27, timeout_s=5)
        ok = received == data and rep.sha256_match
        return {"loopback_lanes": len(rx.addrs), "cut_lane": a.cut, "bytes": len(data), "match": ok,
                "sha256": hashlib.sha256(data).hexdigest(), "elapsed_ms": rep.elapsed_ms,
                "lane_tx": rep.lane_tx_counts, "reconnects": rep.reconnects, "exit_code": 0 if ok else 1}
    finally:
        rx.close()


def _harness(a):
    from .app_harness import UniversalAppHarnessEngine

    eng = UniversalAppHarnessEngine(a.state / "app_harness")
    if a.action == "status":
        return eng.status()
    if a.action == "discover":
        return eng.discover_organs(index_kioxia=False)
    if a.action == "undo":
        return eng.undo(a.session)
    if a.action == "redo":
        return eng.redo(a.session)
    if a.action == "history":
        return eng.history(a.session)
    if a.action == "macros":
        return eng.list_macros()
    if a.action == "assimilate":
        return eng.assimilate_diff(a.name, a.before, a.after)
    if a.action == "replay":
        return eng.replay_macro(a.name, [str(p) for p in a.files], session_id=a.session)
    params = json.loads(a.params) if a.params else {}
    if a.file:
        params["path"] = str(a.file)
    if a.output:
        params["output"] = str(a.output)
    return eng.execute(a.organ, a.organ_action, params, session_id=a.session)


def _memory(a):
    from ..omega_spine.mnemosyne_cortex import get_mnemosyne_cortex

    db_p = getattr(a, "db", None)
    cortex = get_mnemosyne_cortex(db_path=db_p) if db_p else get_mnemosyne_cortex()
    cg = cortex.chrono
    if a.action == "status":
        return cg.status()
    if a.action == "remember":
        return cg.remember(
            a.content,
            repo=a.repo,
            scope_user=a.user,
            scope_agent=a.agent,
            subject=a.subject,
            predicate=a.predicate,
            obj=a.object,
            index_kioxia=False,
        )
    if a.action == "recall":
        return cg.recall(
            a.query,
            repo=a.repo,
            scope_user=a.user or None,
            as_of=a.as_of or None,
            include_history=bool(a.history),
            top_k=int(a.top_k),
        )
    if a.action == "timeline":
        return cg.timeline(a.entity, repo=a.repo)
    if a.action == "shifts":
        shs = cg.rule_shift_whisper(a.repo, query_text=a.query, window_hours=float(a.hours), limit=int(a.limit))
        return {"ok": True, "rule_shifts": shs, "count": len(shs)}
    return cg.supersede(a.old_id, a.content, repo=a.repo)


def _exorcist(a):
    from .kernel_exorcist import KernelExorcistEngine

    eng = KernelExorcistEngine(a.state / "kernel_exorcist")
    try:
        if a.action == "status":
            return eng.status()
        if a.action == "handles":
            return eng.audit_handles(handle_threshold=int(a.threshold))
        if a.action == "win32":
            return eng.win32_native_snapshot()
        if a.action == "enforce":
            return eng.enforce_all(dry_run=bool(a.dry_run), trim_hydra=not bool(a.no_cryo))
        if a.action == "release":
            return eng.release_apartheid()
        if a.action == "cryo":
            return eng.hydra_cryo_sweep(dry_run=bool(a.dry_run))
        if a.action == "hdd-hotspots":
            return eng.scan_hdd_hotspots(dev_root=a.root or None)
        return eng.admission.admit(a.command, agent_id=a.agent)
    finally:
        eng.close()


def _apex(a):
    from .apex_symbiont import ApexSymbiontEngine

    apx = ApexSymbiontEngine(a.state / "apex_symbiont")
    if a.action == "status":
        return apx.status()
    if a.action == "ttl":
        return apx.immune.record_and_predict_ttl()
    if a.action == "autopsy":
        return apx.immune.autopsy_pid(int(a.pid or os.getpid()), sample_s=float(a.sample_s))
    if a.action == "watch-vaccine":
        return apx.immune.scan_watch_storm_repos(roots=[a.root] if a.root else None, apply=bool(a.apply))
    if a.action == "phoenix-capture":
        return apx.phoenix.capture_cryo_capsule(a.name)
    if a.action == "phoenix-resurrect":
        return apx.phoenix.resurrect_capsule(a.name, dry_run=bool(a.dry_run))
    if a.action == "phoenix-hook":
        return apx.phoenix.generate_boot_hook(a.name)
    if a.action == "organs":
        return {"ok": True, "organs": apx.organs.list_organs()}
    if a.action == "hardlink":
        return apx.thermal.hardlink_dedup(a.src, a.dst, dry_run=not bool(a.apply))
    if a.action == "heat-map":
        return apx.thermal.scan_io_heat_map(roots=[a.root] if a.root else None)
    if a.action == "radar":
        return apx.broker.radar_status()
    return apx.broker.route_hardware_job(a.task_kind, requires_os=a.requires_os, requires_tool=a.requires_tool)


def configure(parser):
    parser.add_argument("--state", type=Path, default=Path.home() / ".chimera" / "aether")
    groups = parser.add_subparsers(dest="feature", required=True)

    def group(name, handler, help):
        p = groups.add_parser(name, help=help)
        p.set_defaults(aether_handler=handler)
        return p

    rev = group("revision", _revision, "Capture or exchange content-defined file revisions")
    actions = rev.add_subparsers(dest="action", required=True)
    for name in ("capture", "history", "watch", "warm", "receive"):
        p = actions.add_parser(name)
        p.add_argument("file", type=Path)
        if name == "watch":
            p.add_argument("--seconds", type=int, default=300)
        if name == "warm":
            p.add_argument("--budget", type=int, default=8 * 1024 * 1024)
    for name in ("restore", "export"):
        p = actions.add_parser(name)
        p.add_argument("id")
        p.add_argument("output", type=Path)
        if name == "export":
            p.add_argument("--base", help="A revision the recipient already has")
            p.add_argument("--force-delta", action="store_true", help="Measure the delta even when a full ZIP is smaller")

    capsule = group("capsule", _capsule, "Exchange a hash-pinned workspace with its relative dependencies")
    actions = capsule.add_subparsers(dest="action", required=True)
    save = actions.add_parser("capture", help="Package files from a hash-pinned dependency graph")
    save.add_argument("root", type=Path)
    save.add_argument("graph", type=Path)
    save.add_argument("archive", type=Path, help="New portable archive")
    for name in ("verify", "restore"):
        help_text = ("Check the archive's bytes and optionally the files in an existing directory"
                     if name == "verify" else "Restore all members into a new directory")
        operation = actions.add_parser(name, help=help_text)
        operation.add_argument("archive", type=Path)
        operation.add_argument("id", help="Capsule SHA-256 returned at capture")
        if name == "verify":
            operation.add_argument("directory", type=Path, nargs="?", help="Also check this existing directory")
        else:
            operation.add_argument("directory", type=Path, help="New destination directory")

    work = group("workspace", _workspace, "Save or reopen a selected set of desktop documents, URLs and terminals")
    actions = work.add_subparsers(dest="action", required=True)
    save = actions.add_parser("save")
    save.add_argument("manifest", type=Path)
    save.add_argument("--file", action="append", default=[])
    save.add_argument("--url", action="append", default=[])
    save.add_argument("--terminal", action="append", default=[])
    reopen = actions.add_parser("restore")
    reopen.add_argument("manifest", type=Path)
    reopen.add_argument("--apply", action="store_true", help="Open the entries on this desktop")

    lease = group("lease", _lease, "Hold cooperative file locks while an agent command runs")
    lease.add_argument("--repo", type=Path, default=Path.cwd())
    lease.add_argument("--file", action="append", required=True)
    lease.add_argument("--isolate-at", type=Path, help="New detached worktree for a conflict on a clean repository")
    lease.add_argument("argv", nargs=argparse.REMAINDER)

    reuse = group("reuse", _reuse, "Share verified results within a selected inference context")
    actions = reuse.add_subparsers(dest="action", required=True)
    for name in ("put", "get", "suggest"):
        p = actions.add_parser(name)
        p.add_argument("--context", required=True, type=Path)
        p.add_argument("--question", required=True)
        if name == "put":
            p.add_argument("file", type=Path)
            p.add_argument("--ttl", type=int, default=3600)
        if name == "get":
            p.add_argument("output", type=Path)

    frame = group("frame", _frame, "Encode one selected image on Quick Sync and search OCR")
    actions = frame.add_subparsers(dest="action", required=True)
    rec = actions.add_parser("record")
    source = rec.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", type=Path)
    source.add_argument("--screen", action="store_true")
    rec.add_argument("--ocr-peer", action="store_true", help="Send only this image to svhome for OCR")
    actions.add_parser("find").add_argument("query")
    replay = actions.add_parser("replay")
    replay.add_argument("id")
    replay.add_argument("output", type=Path)

    recall = group("recall", _recall, "Save, find and reopen passages from selected local files or HTTPS pages")
    actions = recall.add_subparsers(dest="action", required=True)
    save = actions.add_parser("save", help="Save one source and its selected passage or note")
    source = save.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", type=Path, help="Local document selected for fingerprinting")
    source.add_argument("--url", help="Exact HTTPS URL, including any existing fragment")
    save.add_argument("--text", help="Selected passage or note; defaults to a selected local text line")
    save.add_argument("--quote", help="Exact words selected on an HTTPS page for a browser text fragment")
    save.add_argument("--context", default="", help="Additional context to keep with this passage")
    save.add_argument("--locator", default="", help="Section label, or a web anchor if the URL has no fragment")
    position = save.add_mutually_exclusive_group()
    position.add_argument("--page", type=int, help="One-based page (PDF links reopen at this page)")
    position.add_argument("--line", type=int, help="One-based source line")
    find = actions.add_parser("find", help="Search saved text and locators without opening sources")
    find.add_argument("query")
    find.add_argument("--limit", type=int, default=10)
    show = actions.add_parser("show", help="Show the passage and verify its selected local file")
    reopen = actions.add_parser("open", help="Verify and open this source in a viewer")
    for command in (show, reopen):
        command.add_argument("id")
    for command in (save, find, show, reopen):
        command.add_argument("--scope", default="default", help="Name of the local collection (default: default)")

    parcel = group("parcel", _parcel, "Send a selected payload or convert delimited clipboard data")
    actions = parcel.add_subparsers(dest="action", required=True)
    for name in ("key", "send", "get", "convert"):
        p = actions.add_parser(name)
        if name != "convert":
            p.add_argument("--key", type=Path, required=True)
        if name in ("send", "get"):
            p.add_argument("--peer", default="svhome")
        if name in ("send", "convert"):
            source = p.add_mutually_exclusive_group(required=True)
            source.add_argument("--file", type=Path)
            source.add_argument("--clipboard", action="store_true")
        if name == "get":
            p.add_argument("id")
        if name == "send":
            p.add_argument("--ttl", type=int, default=60)
        if name in ("get", "convert"):
            p.add_argument("output", type=Path)
            p.add_argument("--format", choices=("csv", "json", "xlsx", "markdown"), required=name == "convert")

    admission = groups.add_parser("admit", aliases=["batch"], help="Assess capacity; batch also runs syntax checks")
    admission.set_defaults(aether_handler=_admission)
    admission.add_argument("--repo", type=Path, default=Path.cwd(),
                           help="Local workspace to check. A peer job receives this working snapshot.")
    admission.add_argument("--remote-root", help="Check this existing svhome checkout instead of --repo")
    admission.add_argument("--observe-seconds", type=int, default=0)
    admission.add_argument("--guard-policy", type=Path, help="Receiver limits and loopback service health URLs as JSON")
    admission.add_argument("--run", action="store_true")
    colab = group("colab", _colab, "Inspect or run a selected job through svhome's Colab CLI")
    colab.add_argument("--profile", choices=("CPU", "CPU_HIGH_MEM", "T4", "L4"), default="CPU")
    colab.add_argument("--peer-script", default="")
    colab.add_argument("--run", action="store_true", help="Start a provider runtime using your account")
    bond = group("bond", _bond, "Measure a CHIMERA transfer over two independent loopback UDP sockets")
    bond.add_argument("--cut", action="store_true", help="Cut the first logical lane after one generation")
    bond.add_argument("--source", nargs=2, metavar=("IP_A", "IP_B"), help="Bind the two test lanes to local IPv4 addresses")

    har = group("harness", _harness, "Agent-native JSON organs (Excel, Word, AutoCAD headless/DXF) with cryptographic Ctrl+Z")
    h_act = har.add_subparsers(dest="action", required=True)
    for name in ("status", "discover", "macros"):
        h_act.add_parser(name)
    for name in ("undo", "redo", "history"):
        p = h_act.add_parser(name)
        p.add_argument("--session", default="default")
    hx = h_act.add_parser("exec", help="Execute a structured JSON organ action")
    hx.add_argument("organ")
    hx.add_argument("organ_action")
    hx.add_argument("--file", type=Path)
    hx.add_argument("--output", type=Path)
    hx.add_argument("--params", default="{}", help="JSON object of action parameters")
    hx.add_argument("--session", default="default")
    ha = h_act.add_parser("assimilate", help="Distill a reusable Macro Spore from before/after file diff")
    ha.add_argument("name")
    ha.add_argument("before", type=Path)
    ha.add_argument("after", type=Path)
    hr = h_act.add_parser("replay", help="Replay a distilled Macro Spore on target files")
    hr.add_argument("name")
    hr.add_argument("files", nargs="+", type=Path)
    hr.add_argument("--session", default="default")

    mem = group("memory", _memory, "CHIMERA Chrono-Mnemosyne (Mem0++ zero-LLM bi-temporal memory graph)")
    mem.add_argument("--db", type=Path, default=None, help="Optional explicit SQLite DB path")
    m_act = mem.add_subparsers(dest="action", required=True)
    m_act.add_parser("status")
    mr = m_act.add_parser("remember", help="Append a bi-temporal fact/directive with auto-supersede")
    mr.add_argument("content")
    mr.add_argument("--repo", default="global")
    mr.add_argument("--user", default="owner")
    mr.add_argument("--agent", default="cli")
    mr.add_argument("--subject", default="")
    mr.add_argument("--predicate", default="")
    mr.add_argument("--object", default="")
    mq = m_act.add_parser("recall", help="Hybrid FTS5+VSA+Graph+Ebbinghaus temporal recall")
    mq.add_argument("query")
    mq.add_argument("--repo", default="")
    mq.add_argument("--user", default="")
    mq.add_argument("--as-of", dest="as_of", default="")
    mq.add_argument("--history", action="store_true")
    mq.add_argument("--top-k", dest="top_k", type=int, default=8)
    mt = m_act.add_parser("timeline", help="Show full chronological evolution for an entity")
    mt.add_argument("entity")
    mt.add_argument("--repo", default="")
    ms = m_act.add_parser("shifts", help="Show recent auto-detected rule shifts")
    ms.add_argument("--repo", default="")
    ms.add_argument("--query", default="")
    ms.add_argument("--hours", type=float, default=168.0)
    ms.add_argument("--limit", type=int, default=12)
    msup = m_act.add_parser("supersede", help="Explicitly supersede an existing memory id")
    msup.add_argument("old_id")
    msup.add_argument("content")
    msup.add_argument("--repo", default="global")

    exo = group("exorcist", _exorcist, "CHIMERA Kernel-Exorcist (7-pillar handle/CPU/HDD/Cryo/Exile/Admission rescue)")
    e_act = exo.add_subparsers(dest="action", required=True)
    e_act.add_parser("status")
    e_act.add_parser("win32")
    e_act.add_parser("release")
    eh = e_act.add_parser("handles")
    eh.add_argument("--threshold", type=int, default=3000)
    ee = e_act.add_parser("enforce")
    ee.add_argument("--dry-run", action="store_true")
    ee.add_argument("--no-cryo", action="store_true")
    ec = e_act.add_parser("cryo")
    ec.add_argument("--dry-run", action="store_true")
    ehs = e_act.add_parser("hdd-hotspots")
    ehs.add_argument("--root", default="")
    ea = e_act.add_parser("admit")
    ea.add_argument("command")
    ea.add_argument("--agent", default="cli")

    apx_g = group("apex", _apex, "CHIMERA Apex-Symbiont (6-pillar Immune/Shadow/Phoenix/Organ/Hardlink/Broker)")
    a_act = apx_g.add_subparsers(dest="action", required=True)
    a_act.add_parser("status")
    a_act.add_parser("ttl")
    a_act.add_parser("organs")
    a_act.add_parser("radar")
    aa = a_act.add_parser("autopsy")
    aa.add_argument("--pid", type=int, default=0)
    aa.add_argument("--sample-s", type=float, default=0.0)
    aw = a_act.add_parser("watch-vaccine")
    aw.add_argument("--root", default="")
    aw.add_argument("--apply", action="store_true")
    apc = a_act.add_parser("phoenix-capture")
    apc.add_argument("--name", default="latest")
    apr = a_act.add_parser("phoenix-resurrect")
    apr.add_argument("--name", default="latest")
    apr.add_argument("--dry-run", action="store_true")
    aph = a_act.add_parser("phoenix-hook")
    aph.add_argument("--name", default="latest")
    ahl = a_act.add_parser("hardlink")
    ahl.add_argument("src")
    ahl.add_argument("dst")
    ahl.add_argument("--apply", action="store_true")
    ahm = a_act.add_parser("heat-map")
    ahm.add_argument("--root", default="")
    abr = a_act.add_parser("broker")
    abr.add_argument("--task-kind", default="generic")
    abr.add_argument("--requires-os", default="")
    abr.add_argument("--requires-tool", default="")


def execute(args):
    result = args.aether_handler(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result.get("exit_code", 0) if isinstance(result, dict) else 0
