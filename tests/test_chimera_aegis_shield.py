"""Verification suite for CHIMERA-AEGIS Zero-Lag Compiler Shield, Linux Thermal Probe & WoL Reflex."""

from __future__ import annotations

import socket
import time
from pathlib import Path

import pytest

from chimera_tp.omega_spine.csharp_xray import (
    CSharpBuildMemoizer,
    compute_csharp_build_fingerprint,
    cooperative_dotnet_command,
)
from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
from chimera_tp.omega_spine.iron_cage import IronCage, SingleflightCommandCache
from chimera_tp.platform.genesis.linux_probe import temperature
from chimera_tp.platform.mycelium_mesh import (
    MyceliumMeshEngine,
    build_wol_magic_packet,
    normalize_mac_address,
)


def test_linux_probe_prefers_real_cpu_temp_over_bogus_acpitz(tmp_path: Path) -> None:
    thermal = tmp_path / "thermal"
    z5 = thermal / "thermal_zone5"
    z6 = thermal / "thermal_zone6"
    z5.mkdir(parents=True)
    z6.mkdir(parents=True)
    (z5 / "type").write_text("acpitz\n", encoding="ascii")
    (z5 / "temp").write_text("114000\n", encoding="ascii")
    (z6 / "type").write_text("x86_pkg_temp\n", encoding="ascii")
    (z6 / "temp").write_text("69000\n", encoding="ascii")

    assert temperature(thermal_root=thermal, hwmon_root=tmp_path / "no_hwmon") == 69.0

    # Even without x86_pkg_temp, bogus >=105C acpitz placeholder is rejected, falling back to hwmon k10temp
    (z6 / "type").write_text("acpitz\n", encoding="ascii")
    (z6 / "temp").write_text("114000\n", encoding="ascii")
    hw0 = tmp_path / "hwmon" / "hwmon0"
    hw0.mkdir(parents=True)
    (hw0 / "name").write_text("k10temp\n", encoding="ascii")
    (hw0 / "temp1_input").write_text("51500\n", encoding="ascii")
    assert temperature(thermal_root=thermal, hwmon_root=tmp_path / "hwmon") == 51.5


def test_cooperative_dotnet_and_blake2s_build_memoizer(tmp_path: Path) -> None:
    assert cooperative_dotnet_command("dotnet build Stacorp.Pccc.slnx -c Release") == (
        "dotnet build Stacorp.Pccc.slnx -c Release -m:4 --disable-build-servers"
    )
    assert cooperative_dotnet_command("dotnet test Demo.Tests.csproj --no-restore") == (
        "dotnet test Demo.Tests.csproj --no-restore -m:4 --disable-build-servers"
    )
    # Already governed or piped -> untouched
    assert cooperative_dotnet_command("dotnet build Demo.csproj -m:2") is None
    assert cooperative_dotnet_command("dotnet build Demo.csproj --disable-build-servers") is None
    assert cooperative_dotnet_command("dotnet build Demo.csproj | Select-Object -Last 5") is None

    # Create sample C# repo
    (tmp_path / "Demo.csproj").write_text("<Project Sdk='Microsoft.NET.Sdk' />", encoding="utf-8")
    cs_file = tmp_path / "Program.cs"
    cs_file.write_text("public class Program { public static void Main() {} }\n", encoding="utf-8")

    fp1 = compute_csharp_build_fingerprint(tmp_path)
    assert len(fp1) == 32

    memo = CSharpBuildMemoizer()
    assert memo.lookup(tmp_path, "dotnet build Demo.csproj") is None
    assert memo.record_green(
        tmp_path,
        "dotnet build Demo.csproj -m:4 --disable-build-servers",
        summary="Build succeeded. 0 Error(s)",
    )
    # Raw command matches healed receipt seamlessly!
    hit = memo.lookup(tmp_path, "dotnet build Demo.csproj")
    assert hit is not None
    assert hit["fingerprint"] == fp1

    # Editing any .cs file invalidates BLAKE2s tree fingerprint immediately
    cs_file.write_text("public class Program { public static int Main() => 0; }\n", encoding="utf-8")
    fp2 = compute_csharp_build_fingerprint(tmp_path)
    assert fp2 != fp1
    assert memo.lookup(tmp_path, "dotnet build Demo.csproj") is None


def test_hook_router_heals_dotnet_and_disables_competing_precog_build_by_default(tmp_path: Path) -> None:
    (tmp_path / "MyApp.csproj").write_text("<Project Sdk='Microsoft.NET.Sdk' />", encoding="utf-8")
    (tmp_path / "App.cs").write_text("public class App {}\n", encoding="utf-8")
    rt = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True)
    try:
        assert rt.precog.enable_dotnet_build is False
        # Claude/generic hook format
        pre = rt.hooks.handle_event(
            "PreToolUse",
            {
                "conversation_id": "cid-aegis",
                "workspace_roots": [str(tmp_path)],
                "tool_name": "run_command",
                "tool_input": {"CommandLine": "dotnet build MyApp.slnx -c Release"},
            },
        )
        assert pre["decision"] == "allow"
        assert pre.get("overwrite") == {
            "CommandLine": "dotnet build MyApp.slnx -c Release -m:4 --disable-build-servers"
        }

        # Antigravity strict protojson wire format + PostToolUse green build receipt -> 0ms short-circuit
        rt.hooks.handle_event(
            "PostToolUse",
            {
                "conversationId": "cid-aegis",
                "workspacePaths": [str(tmp_path)],
                "toolCall": {
                    "name": "run_command",
                    "arguments": {"CommandLine": "dotnet build MyApp.slnx -c Release -m:4 --disable-build-servers"},
                },
                "output": "Build succeeded. 0 Warning(s) 0 Error(s)",
            },
        )
        pre_hit = rt.hooks.handle_event(
            "PreToolUse",
            {
                "conversationId": "cid-aegis",
                "workspacePaths": [str(tmp_path)],
                "toolCall": {
                    "name": "run_command",
                    "arguments": {"CommandLine": "dotnet build MyApp.slnx -c Release"},
                },
            },
            strict_wire=True,
        )
        assert pre_hit["decision"] == "allow"
        assert "C# BLAKE2s Tree=" in pre_hit["overwrite"]["CommandLine"]
    finally:
        rt.close()


def test_iron_cage_per_entry_ttl_and_background_sweeper() -> None:
    sf = SingleflightCommandCache(ttl_s=0.1, max_entries=16)
    sf.put("long_build", {"ok": True}, ttl_s=10.0)
    time.sleep(0.18)
    assert sf.get("long_build") == {"ok": True}

    cage = IronCage()
    try:
        started = cage.start_sweeper(interval_s=1.0)
        assert started is True
        time.sleep(0.15)
        st = cage.status()
        assert st["sweeper_active"] is True
        assert st["sweep_count"] >= 1
        cage.stop_sweeper()
        assert cage.status()["sweeper_active"] is False
    finally:
        cage.close()


def test_wake_on_lan_magic_packet_and_arp_harvest(tmp_path: Path) -> None:
    assert normalize_mac_address("A0-B1-C2-D3-E4-F5") == "a0:b1:c2:d3:e4:f5"
    assert normalize_mac_address("00:00:00:00:00:00") == ""
    pkt = build_wol_magic_packet("A0:B1:C2:D3:E4:F5")
    assert len(pkt) == 102
    assert pkt[:6] == b"\xff" * 6
    assert pkt[6:12] == bytes.fromhex("a0b1c2d3e4f5")
    assert pkt == b"\xff" * 6 + bytes.fromhex("a0b1c2d3e4f5") * 16

    with pytest.raises(ValueError):
        build_wol_magic_packet("not-a-mac")

    mesh = MyceliumMeshEngine(chimera_dir=tmp_path / "chimera", node_name="win-desktop")
    mesh.register_peer(
        name="DaoChienThang",
        endpoints=["http://192.168.1.7:9780"],
        lan_ip="192.168.1.7",
        tailscale_ip="100.87.148.30",
    )
    hres = mesh.harvest_arp_macs(arp_override={"192.168.1.7": "AA-BB-CC-11-22-33"})
    assert hres["updated_peers"] == {"DaoChienThang": "aa:bb:cc:11:22:33"}

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as rx:
        rx.bind(("127.0.0.1", 0))
        rx.settimeout(2.0)
        rx_port = rx.getsockname()[1]
        wres = mesh.wake_peer(
            name="DaoChienThang",
            broadcast_ip="127.0.0.1",
            port=rx_port,
            relay_via_hub=False,
        )
        assert wres["ok"] is True
        assert wres["mac"] == "aa:bb:cc:11:22:33"
        data, _ = rx.recvfrom(256)
        assert data == build_wol_magic_packet("aa:bb:cc:11:22:33")
