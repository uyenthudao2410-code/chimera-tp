"""Changing test selection must not turn a worker identity into a product receipt."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from chimera_tp.omega_spine import dotnet_build as build
from chimera_tp.omega_spine import dotnet_graph as graph
from chimera_tp.omega_spine import dotnet_replay as replay
from chimera_tp.omega_spine.dotnet_compiler import CompilerSession


class Worker:
    def __init__(self, cage, executable):
        self.done = False
        self.pipe = "pipe"
        self.pid = id(self)

    def alive(self):
        return not self.done

    def close(self):
        self.done = True


def identity(name, product, scope):
    return graph.BuildIdentity(name, product, tuple(scope))


def test_changed_selection_never_inherits_an_unmatched_product():
    session = CompilerSession(None, factory=Worker)
    keys = [identity("worker", "full", ["A", "B"]), identity("worker", "one", ["B"]),
            identity("worker", "changed-assets", ["B"]), identity("other-env", "one", ["B"])]
    try:
        for i, key in enumerate(keys):
            with session.borrow(key, None) as lease:
                assert lease.previous is None
                assert lease.reused is (i in (1, 2))
                if not i:
                    initial = lease.pid
                    first = session._worker
                if i in (1, 2):
                    assert lease.pid == initial and not first.done
                if i == 3:
                    assert first.done and lease.pid != initial
                lease.verified_build = ("proof", i)
            with session.borrow(key, None) as current:
                assert current.reused and current.previous == ("proof", i)
                current.verified_build = current.previous
        assert session.reap_idle(0)
        assert session.verified_state() == (None, None)
    finally:
        session.close()


def test_disjoint_workspaces_and_unknown_key_shapes_stay_cold():
    session = CompilerSession(None, factory=Worker)
    try:
        with session.borrow("A", None) as first:
            first.verified_build = "OK"
        with session.borrow("B", None) as second:
            assert not second.reused and second.previous is None
            second.verified_build = "OK"
    finally:
        session.close()


@pytest.mark.parametrize("fault", [
    "none", "inactive_edit", "changed_key", "artifacts", "new_scope", "disabled",
    "incompatible", "no_proof", "same_scope", "no_lease",
])
def test_superset_is_an_optional_hint_only(tmp_path, monkeypatch, fault):
    old = identity("one", "products", ["A", "B"])
    proof = SimpleNamespace(inputs={"A": "a", "B": "b"}, unchanged=lambda _: fault != "artifacts")
    key = old if fault != "changed_key" else identity("one", "new", old.tests)
    state = (None, None) if fault == "no_lease" else (old, None if fault == "no_proof" else proof)
    session = SimpleNamespace(verified_state=lambda: state)
    selected = ("X",) if fault == "new_scope" else (old.tests if fault == "same_scope" else ("B",))
    narrow = SimpleNamespace(tests=selected, repo=tmp_path, projects={n: object() for n in selected})
    wide = SimpleNamespace(tests=old.tests, repo=tmp_path,
                           dirty=lambda _: {"A"} if fault == "inactive_edit" else {"B"})

    def discover(root, tests, manifest):
        assert root == tmp_path and tuple(tests) == old.tests
        if fault == "incompatible":
            raise graph.Unsupported("unsupported")
        return wide

    monkeypatch.setattr(graph, "discover", discover)
    monkeypatch.setattr(build, "_warm_sdk", lambda *args: (Path("compiler"), key))
    monkeypatch.setenv("CHIMERA_DOTNET_SCOPE", "0" if fault == "disabled" else "1")
    candidate = build._warm_scope(session, narrow, {}, "exe", "env")
    assert (candidate is not None) is (fault == "none")
    if candidate is not None:
        assert candidate == (wide, (Path("compiler"), key))


def test_verified_replay_consumes_each_project_reference_exactly_once(tmp_path):
    project = SimpleNamespace(path=tmp_path / "Web.csproj", sources={tmp_path / "App.cs"},
                              dependencies={"Core"}, packages=())
    product = SimpleNamespace(intermediate=tmp_path / "obj/Web.dll", refint=tmp_path / "refint/Web.dll",
                              target=tmp_path / "bin/Web.dll", generated=[], supplementary=[])
    args = ["/noconfig", "/target:library", "/debug:portable", "/deterministic+", "/nostdlib+",
            "/out:obj/Web.dll", "/refout:refint/Web.dll", "App.cs"]
    ref = "/reference:refs/Core.dll"
    paths = {tmp_path / "refs/Core.dll"}
    assert replay.bind(project, product, args + [ref], tmp_path, references=paths)
    for other in ([], [ref, ref], ["/reference:other.dll"], ["/analyzer:refs/Core.dll"]):
        assert replay.bind(project, product, args + other, tmp_path, references=paths) is None
    assert replay.bind(project, product, args + [ref], tmp_path) is None
