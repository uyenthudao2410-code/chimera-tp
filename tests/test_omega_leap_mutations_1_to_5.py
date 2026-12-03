"""End-to-end unit tests for CHIMERA-OMEGA Mutations 1 through 5."""

from __future__ import annotations

import os
import socket
import subprocess
from pathlib import Path

import pytest

from chimera_tp.omega_spine.csharp_xray import plan_surgical_dotnet_build
from chimera_tp.omega_spine.devdrive_wormhole import (
    is_reparse_dir,
    mount_csharp_obj_wormhole,
    prepare_devdrive_build_env,
    unmount_csharp_obj_wormhole,
)
from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
from chimera_tp.omega_spine.iron_cage import IronCage
from chimera_tp.omega_spine.streamable_mcp import _collect_dirty_overlay_bundle
from chimera_tp.platform.mycelium_mesh import MyceliumMeshEngine, build_wol_magic_packet


def test_mutation_1_devdrive_wormhole_mount_and_unmount(tmp_path: Path) -> None:
    fake_devdrive = tmp_path / "fake_v_drive"
    fake_devdrive.mkdir()
    env = prepare_devdrive_build_env({}, dev_drive=fake_devdrive)
    assert env is not None
    assert Path(env["TEMP"]).is_dir()
    assert ".chimera-forge" in env["TEMP"]

    repo = tmp_path / "SampleCad"
    proj_dir = repo / "src" / "CadCore"
    obj_dir = proj_dir / "obj"
    obj_dir.mkdir(parents=True)
    (proj_dir / "CadCore.csproj").write_text("<Project Sdk='Microsoft.NET.Sdk' />", encoding="utf-8")
    (obj_dir / "project.assets.json").write_text('{"version": 3}', encoding="utf-8")

    m1 = mount_csharp_obj_wormhole(repo, dev_drive=fake_devdrive)
    assert m1["ok"] is True
    assert m1["mounted_count"] == 1
    assert is_reparse_dir(obj_dir) is True
    assert (obj_dir / "project.assets.json").read_text(encoding="utf-8") == '{"version": 3}'

    # Idempotent second mount
    m2 = mount_csharp_obj_wormhole(repo, dev_drive=fake_devdrive)
    assert m2["ok"] is True
    assert m2["already_linked_count"] == 1

    # Clean unmount restores files into local directory
    u1 = unmount_csharp_obj_wormhole(repo, restore_files=True)
    assert u1["ok"] is True
    assert u1["unmounted_count"] == 1
    assert is_reparse_dir(obj_dir) is False
    assert (obj_dir / "project.assets.json").read_text(encoding="utf-8") == '{"version": 3}'


def test_mutation_2_dag_surgical_compile_hijack(tmp_path: Path) -> None:
    # 4-project C# solution: Core <- Domain <- LeafPlugin, plus UnrelatedTool -> Core
    for name, ref in (
        ("Core", ""),
        ("Domain", "../Core/Core.csproj"),
        ("LeafPlugin", "../Domain/Domain.csproj"),
        ("UnrelatedTool", "../Core/Core.csproj"),
    ):
        pdir = tmp_path / "src" / name
        (pdir / "obj").mkdir(parents=True)
        (pdir / "bin" / "Release").mkdir(parents=True)
        (pdir / "obj" / "project.assets.json").write_text("{}", encoding="utf-8")
        (pdir / "bin" / "Release" / f"{name}.dll").write_bytes(b"MZ_FAKE_DLL")
        ref_xml = f"<ItemGroup><ProjectReference Include=\"{ref}\" /></ItemGroup>" if ref else ""
        (pdir / f"{name}.csproj").write_text(
            f"<Project Sdk='Microsoft.NET.Sdk'>{ref_xml}</Project>", encoding="utf-8"
        )
        (pdir / f"{name}Service.cs").write_text(f"public class {name}Service {{}}\n", encoding="utf-8")

    (tmp_path / "BigSuite.slnx").write_text("<Solution />", encoding="utf-8")

    plan = plan_surgical_dotnet_build(
        tmp_path,
        "dotnet build BigSuite.slnx -c Release",
        ["src/LeafPlugin/LeafPluginService.cs"],
    )
    assert plan is not None
    assert plan["target_csproj"] == "src/LeafPlugin/LeafPlugin.csproj"
    assert plan["skip_dependencies"] is True
    assert '--no-dependencies' in plan["rewritten_cmd"]
    assert '"src/LeafPlugin/LeafPlugin.csproj"' in plan["rewritten_cmd"]

    # End-to-end HookRouter PreToolUse rewrite when session touched LeafPluginService.cs
    rt = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True)
    try:
        rt.sessions.register("cid-surg", tmp_path)
        rt.sessions.record_touched_file("cid-surg", "src/LeafPlugin/LeafPluginService.cs")
        pre = rt.hooks.handle_event(
            "PreToolUse",
            {
                "conversationId": "cid-surg",
                "workspacePaths": [str(tmp_path)],
                "toolCall": {
                    "name": "run_command",
                    "arguments": {"CommandLine": "dotnet build BigSuite.slnx -c Release"},
                },
            },
            strict_wire=True,
        )
        assert pre["decision"] == "allow"
        ov_cmd = pre["overwrite"]["CommandLine"]
        assert '"src/LeafPlugin/LeafPlugin.csproj"' in ov_cmd
        assert "--no-dependencies" in ov_cmd
        assert "--disable-build-servers" in ov_cmd

        # Touching a .csproj file disables surgical skip so full graph is evaluated safely
        rt.sessions.record_touched_file("cid-surg", "src/LeafPlugin/LeafPlugin.csproj")
        pre_full = rt.hooks.handle_event(
            "PreToolUse",
            {
                "conversationId": "cid-surg",
                "workspacePaths": [str(tmp_path)],
                "toolCall": {
                    "name": "run_command",
                    "arguments": {"CommandLine": "dotnet build BigSuite.slnx -c Release"},
                },
            },
            strict_wire=True,
        )
        assert "BigSuite.slnx" in pre_full["overwrite"]["CommandLine"]
        assert "--no-dependencies" not in pre_full["overwrite"]["CommandLine"]
    finally:
        rt.close()


def test_mutation_3_dirty_overlay_bundle_collects_uncommitted_edits(tmp_path: Path) -> None:
    repo = tmp_path / "git_repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo, check=True)
    (repo / "mod.py").write_text("X = 1\n", encoding="utf-8")
    (repo / "old.py").write_text("OLD = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    # Create uncommitted edit + untracked file + deleted file
    (repo / "mod.py").write_text("X = 2\n", encoding="utf-8")
    (repo / "new_test.py").write_text("def test_x(): assert True\n", encoding="utf-8")
    (repo / "old.py").unlink()

    bundle = _collect_dirty_overlay_bundle(repo)
    assert bundle is not None
    tar_b64, deleted = bundle
    assert len(tar_b64) > 20
    assert "old.py" in deleted


def test_mutation_4_elastic_forge_auto_wake_and_sleep_guard(tmp_path: Path) -> None:
    mesh = MyceliumMeshEngine(chimera_dir=tmp_path / "chimera", node_name="win-desktop")
    mesh.set_mode("federated")

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as rx:
        rx.bind(("127.0.0.1", 0))
        rx.settimeout(2.0)
        rx_port = rx.getsockname()[1]

        mesh.register_peer(
            name="DaoChienThang",
            endpoints=["http://127.0.0.1:59999"],  # offline port
            role="home_forge",
            lan_ip="127.0.0.1",
            mac="00:d8:61:a9:c6:ee",
        )
        # Force wake evaluation under burst workload (override wake_peer port via direct call check)
        ef = mesh.evaluate_elastic_forge(workload="csharp_solution_build", cpu_pct=85.0, auto_wake=False)
        assert ef["action"] == "would_wake"
        assert ef["target_peer"] == "DaoChienThang"

        # Primary workstation with elastic_auto_sleep=False must NEVER be eligible for auto-sleep
        sg = mesh.evaluate_idle_sleep_guard(idle_threshold_s=0.0, active_jobs=0, execute_sleep=False)
        assert sg["ok"] is True
        assert sg["elastic_auto_sleep"] is False
        assert sg["eligible"] is False


def test_mutation_5_cryo_leaf_working_set_sculptor_safety() -> None:
    cage = IronCage()
    try:
        res = cage.cryo_sculpt_working_sets(min_ws_mb=512.0, idle_probe_ms=30, max_targets=4)
        assert res["ok"] is True
        assert "reclaimed_mb" in res
        st = cage.status()
        assert st["cryo_sculpts"] >= (1 if os.name == "nt" else 0)
    finally:
        cage.close()
