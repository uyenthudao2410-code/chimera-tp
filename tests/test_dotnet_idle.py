"""A parked receipt never keeps Roslyn alive or replaces a fresh test run."""
from __future__ import annotations

import dataclasses
import itertools
import threading
from types import SimpleNamespace

import pytest

from chimera_tp.omega_spine.dotnet_artifacts import Product, Proof
from chimera_tp.omega_spine.dotnet_compiler import CompilerSession
from chimera_tp.omega_spine.dotnet_graph import BuildIdentity


class Worker:
    sequence = itertools.count(1)

    def __init__(self, *_):
        self.pid = next(self.sequence)
        self.pipe = f"test-{self.pid}"
        self.done = threading.Event()

    def alive(self):
        return not self.done.is_set()

    def close(self):
        self.done.set()


def key(root):
    return BuildIdentity("a" * 64, "b" * 64, ("Unit/Unit.csproj",), str(root))


def product(root):
    obj = root / "Unit" / "obj"
    dll = root / "Unit" / "bin" / "Unit.dll"
    item = Product(dll, obj / dll.name, obj / "refint" / dll.name, obj / "ref" / dll.name,
                   (obj / "shared.props",), ((obj / "generated.cs", "a" * 64),), True)
    return Proof({"Unit": "a" * 64}, {"Unit": item}, {"Unit": "b" * 64}, {"Unit": "c" * 64},
                 "d" * 64, {dll: "c" * 64}, {"Unit": ("/debug:portable", "a b.cs")},
                 {"Unit/Unit.csproj": "e" * 64})


@pytest.fixture
def session(monkeypatch):
    monkeypatch.delenv("CHIMERA_DOTNET_RESUME", raising=False)
    worker = CompilerSession(None, idle_s=.025, factory=Worker)
    try:
        yield worker
    finally:
        worker.close()


def retire(session, root, proof=None):
    with session.borrow(key(root), None) as lease:
        lease.verified_build = proof or product(root)
        handle = session._worker
    assert handle.done.wait(2)
    assert session.verified_state() == (None, None)
    assert session._worker is session._receipt is None
    return handle


def test_renewal_is_local_verified_bounded_and_opt_in(session, tmp_path, monkeypatch):
    from chimera_tp.omega_spine import dotnet_compiler, iron_cage

    now = [1000.0]
    load = [77]
    monkeypatch.setattr(dotnet_compiler, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(iron_cage, "_host_memory_load_pct", lambda: load[0])
    monkeypatch.delenv("CHIMERA_DOTNET_ACTIVITY_LEASE", raising=False)
    session._idle_s = 45
    with session.borrow(key(tmp_path), None) as lease:
        lease.verified_build = product(tmp_path)
    timer = session._timer
    now[0] += 20
    assert not session.note_csharp_activity(tmp_path)
    monkeypatch.setenv("CHIMERA_DOTNET_ACTIVITY_LEASE", "1")
    assert not session.note_csharp_activity(tmp_path / "other")
    for load[0] in (0, 90, 99):
        assert not session.note_csharp_activity(tmp_path)
    load[0] = 70
    assert session.note_csharp_activity(tmp_path)
    for _ in range(6):
        now[0] += 40
        assert not session.reap_idle(45)
        assert session.note_csharp_activity(tmp_path)
    assert session._timer is timer
    now[0] = 1300
    assert not session.note_csharp_activity(tmp_path)
    assert session.reap_idle(45)
    assert session.parked_hint(tmp_path) and not session.note_csharp_activity(tmp_path)


def test_pressure_cancels_extension_at_the_original_deadline(session, tmp_path, monkeypatch):
    from chimera_tp.omega_spine import dotnet_compiler, iron_cage

    now = [1000.0]
    monkeypatch.setattr(dotnet_compiler, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setenv("CHIMERA_DOTNET_ACTIVITY_LEASE", "1")
    monkeypatch.setattr(iron_cage, "_host_memory_load_pct", lambda: 75)
    session._idle_s = 45
    with session.borrow(key(tmp_path), None) as lease:
        lease.verified_build = product(tmp_path)
        assert not session.note_csharp_activity(tmp_path)
    now[0] += 35
    assert session.note_csharp_activity(tmp_path)
    now[0] += 10
    monkeypatch.setattr(iron_cage, "_host_memory_load_pct", lambda: 92)
    assert session.reap_idle(45)


def test_retired_test_only_lease_starts_no_worker_and_cannot_extend_ttl(session, tmp_path):
    retire(session, tmp_path)
    ticket = session.parked_hint(tmp_path)
    assert ticket is not None and session.parked_hint(tmp_path / "other") is None
    expiry = session._timer
    session._factory = lambda *_: pytest.fail("an unchanged graph must not start a compiler")
    for _ in range(2):
        with session.borrow(key(tmp_path), None, ticket=ticket, test_only=True) as lease:
            assert lease.test_only and not lease.pid and not lease.pipe and not lease.reused
            assert lease.previous == product(tmp_path)
            assert lease.resumed_bytes == len(ticket.data)
            assert session.parked_hint(tmp_path) is None
            with session.borrow(key(tmp_path), None) as other:
                assert other.previous is None and not other.test_only
            lease.verified_build = lease.previous
        assert session._timer is expiry and session.parked_hint(tmp_path) is ticket
    with session.borrow(key(tmp_path), None, ticket=ticket, test_only=True) as lease:
        assert lease.previous is not None
    assert session.parked_hint(tmp_path) is None


@pytest.mark.parametrize("event", ["expired", "replaced", "workspace", "disabled", "damaged", "reset"])
def test_test_only_hint_is_revalidated_under_the_session_lock(session, tmp_path, monkeypatch, event):
    retire(session, tmp_path)
    ticket = session.parked_hint(tmp_path)
    expected = key(tmp_path)
    if event == "expired":
        ticket = session._parked = dataclasses.replace(ticket, expires=0)
    elif event == "replaced":
        session._parked = dataclasses.replace(ticket)
    elif event == "workspace":
        expected = dataclasses.replace(expected, workspace="different")
    elif event == "disabled":
        monkeypatch.setenv("CHIMERA_DOTNET_RESUME", "0")
    elif event == "damaged":
        ticket = session._parked = dataclasses.replace(ticket, data=b"incomplete")
    else:
        session.reap_idle(0)
    session._factory = lambda *_: pytest.fail("expired hint started a compiler")
    with session.borrow(expected, None, ticket=ticket, test_only=True) as lease:
        assert not lease.test_only and lease.previous is None and not lease.resumed_bytes


@pytest.mark.parametrize("fault", [
    "none", "unchanged", "narrow_unchanged", "excluded", "damaged", "new_config",
    "new_dependency", "scope_off", "resume_off", "unsupported", "no_proof", "new_source",
])
def test_retired_scope_is_optional_and_validated_before_use(tmp_path, monkeypatch, fault):
    from chimera_tp.omega_spine import dotnet_build as build
    from chimera_tp.omega_spine import dotnet_graph as graph
    from chimera_tp.omega_spine.dotnet_idle import ParkedBuild

    narrow = fault not in ("unchanged", "new_source")
    wide_key = dataclasses.replace(key(tmp_path), tests=("A", "B"))
    proof = dataclasses.replace(product(tmp_path), inventory={"A": "x", "B": "y"})
    ticket = ParkedBuild.pack(wide_key, proof, 30)
    session = SimpleNamespace(parked_hint=lambda root: None if fault == "no_proof" else ticket)
    dirty = set() if fault in ("unchanged", "narrow_unchanged") else {"A"} if fault == "excluded" else {"B"}
    tests = ("X",) if fault == "new_dependency" else ("B",) if narrow else wide_key.tests
    requested = SimpleNamespace(repo=tmp_path, tests=tests, projects={t: None for t in tests}, dirty=lambda _: dirty)
    wide = SimpleNamespace(repo=tmp_path, tests=wide_key.tests, projects={"A": None, "B": None},
                           dirty=lambda _: dirty)
    config = dataclasses.replace(wide_key, worker="different") if fault == "new_config" else wide_key

    def discover(root, selection, snapshot):
        if fault == "unsupported":
            raise graph.Unsupported("unsupported")
        return wide

    monkeypatch.setattr(graph, "discover", discover)
    monkeypatch.setattr(graph, "configuration", lambda *_: config)
    monkeypatch.setattr(Proof, "unchanged", lambda *_: fault != "damaged")
    monkeypatch.setenv("CHIMERA_DOTNET_SCOPE", "0" if fault == "scope_off" else "1")
    monkeypatch.setenv("CHIMERA_DOTNET_RESUME", "0" if fault == "resume_off" else "1")
    hint = build._retired_scope(session, requested, {}, "dotnet", None, "env")
    if fault in ("none", "unchanged", "narrow_unchanged"):
        assert hint.graph is (wide if narrow else requested)
        assert hint.key == wide_key and hint.ticket is ticket and hint.proof == proof
        assert hint.test_only is (not dirty)
    else:
        assert hint is None


def test_reap_drops_process_and_restores_only_one_verified_graph(session, tmp_path):
    root = tmp_path / "space and λ"
    old = retire(session, root)
    assert session.verified_key() is None
    with session.borrow(key(root), None) as lease:
        assert not lease.reused and lease.pid != old.pid and lease.pipe != old.pipe
        assert lease.previous == product(root)
        assert 0 < lease.resumed_bytes <= 262144
        assert lease.verified_build is None
        with session.borrow(key(root), None) as other:
            assert other.previous is None and not other.pipe
        # No publication means an unsuccessful verification discards the receipt.
    with session.borrow(key(root), None) as retry:
        assert retry.previous is None and not retry.resumed_bytes


@pytest.mark.parametrize("field", ["worker", "products", "tests", "workspace"])
def test_mismatched_environment_assets_tests_or_root_are_cold(session, tmp_path, field):
    retire(session, tmp_path)
    changed = dataclasses.replace(key(tmp_path), **{field: ("A",) if field == "tests" else "changed"})
    with session.borrow(changed, None) as lease:
        assert lease.previous is None and not lease.resumed_bytes
    with session.borrow(key(tmp_path), None) as lease:
        assert lease.previous is None


@pytest.mark.parametrize("event", ["close", "disable", "expired", "crash", "reset", "corrupt", "over_budget"])
def test_no_recovery_after_lifecycle_or_proof_failure(session, tmp_path, monkeypatch, event):
    active_key = key(tmp_path)
    if event == "crash":
        with session.borrow(active_key, None) as lease:
            session._worker.close()
            lease.verified_build = product(tmp_path)
    elif event == "over_budget":
        huge = dataclasses.replace(product(tmp_path), commands={"Unit": ("X" * (2 << 20),)})
        retire(session, tmp_path, huge)
    else:
        retire(session, tmp_path)
        if event == "close":
            session.close()
        if event == "disable":
            monkeypatch.setenv("CHIMERA_DOTNET_RESUME", "0")
        if event == "expired":
            session._parked = dataclasses.replace(session._parked, expires=0.0)
        if event == "reset":
            session.reap_idle(0)
        if event == "corrupt":
            session._parked = dataclasses.replace(session._parked, data=b"bad")
    with session.borrow(active_key, None) as lease:
        assert not lease.reused and lease.previous is None and not lease.resumed_bytes
    assert session._parked is None


def test_parked_record_is_reclaimed_even_without_a_new_lease(session, tmp_path):
    session._retention_s = .05
    retire(session, tmp_path)
    assert session._parked is not None
    expiry = session._timer
    expiry.join(timeout=2)
    assert not expiry.is_alive()
    assert session._timer is session._parked is None


def test_early_timer_tick_does_not_orphan_a_compiler(session, tmp_path, monkeypatch):
    from chimera_tp.omega_spine import dotnet_compiler

    clock = [10.0]
    monkeypatch.setattr(dotnet_compiler, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    session._idle_s = .075
    with session.borrow(key(tmp_path), None) as lease:
        old = session._worker
        lease.verified_build = product(tmp_path)
    first = session._timer
    first.join(2)
    assert not first.is_alive() and not old.done.is_set()
    clock[0] += 1
    assert old.done.wait(2)
    assert session.verified_key() is None


def test_reaper_does_not_resurrect_a_forced_reset(session, tmp_path):
    session._idle_s = 10
    with session.borrow(key(tmp_path), None) as lease:
        lease.verified_build = product(tmp_path)
    assert session.reap_idle(0)
    with session.borrow(key(tmp_path), None) as lease:
        assert lease.previous is None and not lease.resumed_bytes


def _verify_for_activity(session, tmp_path, monkeypatch, idle_s=12.0):
    from chimera_tp.omega_spine import dotnet_compiler, iron_cage

    now = [1000.0]
    monkeypatch.setattr(dotnet_compiler, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(iron_cage, "_host_memory_load_pct", lambda: 70)
    monkeypatch.setenv("CHIMERA_DOTNET_ACTIVITY_LEASE", "1")
    session._idle_s = idle_s
    # HookRouter normalizes workspace separators even on Windows.
    with session.borrow(key(tmp_path.as_posix()), None) as lease:
        lease.verified_build = product(tmp_path)
    now[0] += 1.0
    return now[0]


@pytest.mark.parametrize("idle_s, expected", [(9.9, False), (10.0, True), (12.0, True)])
def test_csharp_activity_idle_threshold(session, tmp_path, monkeypatch, idle_s, expected):
    now = _verify_for_activity(session, tmp_path, monkeypatch, idle_s)
    before = session._last_use
    assert session.note_csharp_activity(tmp_path.as_posix()) is expected
    assert session._last_use == (now if expected else before)


def _post_file_event(session, workspace, tool, path, **result):
    from unittest.mock import Mock

    from chimera_tp.omega_spine.hook_router import HookRouter

    router = HookRouter(
        iron_cage=SimpleNamespace(_dotnet_session=session),
        precog=Mock(),
        cortex=Mock(record_tool_outcome=Mock(return_value=None)),
        hive=Mock(),
        mnemosyne_provider=lambda: None,
        quota_shield=Mock(ephemeral_bios=True),
        probe_services=Mock(),
    )
    session._factory = Mock(wraps=session._factory)
    router.handle_event("PostToolUse", {
        "cwd": str(workspace),
        "tool_name": tool,
        "tool_input": {"path": path},
        **result,
    })
    session._factory.assert_not_called()


@pytest.mark.parametrize("tool", ["read_file", "edit_file"])
@pytest.mark.parametrize("path", ["Unit/Code.cs", "Unit/Unit.csproj"])
def test_post_tool_use_renews_verified_session(session, tmp_path, monkeypatch, tool, path):
    now = _verify_for_activity(session, tmp_path, monkeypatch)
    worker = session._worker
    _post_file_event(session, tmp_path, tool, path)
    assert session._last_use == now
    assert session._worker is worker and worker.alive()


@pytest.mark.parametrize("tool", ["read_file", "edit_file"])
@pytest.mark.parametrize("case", ["error", "wrong_workspace", "python", "disabled"])
def test_post_tool_use_skips_renewal(session, tmp_path, monkeypatch, tool, case):
    _verify_for_activity(session, tmp_path, monkeypatch)
    before = session._last_use
    workspace = tmp_path / "other" if case == "wrong_workspace" else tmp_path
    path = "Unit/Code.py" if case == "python" else "Unit/Code.cs"
    result = {"error": "operation failed"} if case == "error" else {}
    if case == "disabled":
        monkeypatch.delenv("CHIMERA_DOTNET_ACTIVITY_LEASE")
    _post_file_event(session, workspace, tool, path, **result)
    assert session._last_use == before


def test_post_tool_use_read_never_starts_compiler(session, tmp_path, monkeypatch):
    monkeypatch.setenv("CHIMERA_DOTNET_ACTIVITY_LEASE", "1")
    session._idle_s = 12.0
    _post_file_event(session, tmp_path, "read_file", "Unit/Code.cs")
    assert session._worker is None


def test_csharp_activity_matches_native_workspace_with_forward_slashes(session, tmp_path, monkeypatch):
    from chimera_tp.omega_spine import dotnet_compiler, iron_cage

    now = [1000.0]
    monkeypatch.setattr(dotnet_compiler, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(iron_cage, "_host_memory_load_pct", lambda: 70)
    monkeypatch.setenv("CHIMERA_DOTNET_ACTIVITY_LEASE", "1")
    session._idle_s = 12.0
    with session.borrow(key(tmp_path), None) as lease:
        lease.verified_build = product(tmp_path)
    now[0] += 1.0
    assert session.note_csharp_activity((tmp_path / "other").as_posix()) is False
    assert session.note_csharp_activity(tmp_path.as_posix()) is True


@pytest.mark.parametrize("case", ["exact_dirty", "wider_ok", "expired", "resume_off", "excluded"])
def test_precheck_parked_validates_for_sdk_overlap(tmp_path, monkeypatch, case):
    from chimera_tp.omega_spine import dotnet_build as build
    from chimera_tp.omega_spine import dotnet_graph as graph
    from chimera_tp.omega_spine.dotnet_idle import ParkedBuild

    wide_key = dataclasses.replace(key(tmp_path), tests=("A", "B"))
    proof = dataclasses.replace(product(tmp_path), inventory={"A": "x", "B": "y"})
    ticket = ParkedBuild.pack(wide_key, proof, 30)
    if case == "expired":
        ticket = dataclasses.replace(ticket, expires=0.0)
    monkeypatch.setenv("CHIMERA_DOTNET_RESUME", "0" if case == "resume_off" else "1")
    monkeypatch.setattr(Proof, "unchanged", lambda *_: True)

    narrow = case in ("wider_ok", "excluded")
    dirty = {"A"} if case == "excluded" else {"B"}
    req_tests = ("B",) if narrow else wide_key.tests
    requested = SimpleNamespace(repo=tmp_path, tests=req_tests, projects={t: None for t in req_tests}, dirty=lambda _: dirty)
    wide = SimpleNamespace(repo=tmp_path, tests=wide_key.tests, projects={"A": None, "B": None}, dirty=lambda _: dirty)
    monkeypatch.setattr(graph, "discover", lambda *_: wide)

    pre = build._precheck_parked(ticket, requested, {})
    if case in ("exact_dirty", "wider_ok"):
        cand_graph, cand_proof, cand_dirty, cand_wider, cand_valid = pre
        assert cand_graph is (wide if narrow else requested)
        assert cand_proof == proof and cand_dirty == dirty and cand_wider is narrow and cand_valid is True
    else:
        assert pre is None
