"""Supported local handoffs and opt-in LastKV experiments for the Akashic Swarm-Kernel.

The daemon may query capabilities and read local endocrine policy. Numerical
kernels and file-backed experiments run only in a caller-owned process.
"""

from __future__ import annotations

from importlib.util import find_spec

from .... import __version__


def status() -> dict:
    return {
        "ok": True,
        "stage": "lab",
        "package_version": __version__,
        "interface": "chimera.ouroboros.v1",
        "supported_commands": ("status", "policy", "seal", "attend", "feedback", "shadow", "verify",
                               "bench", "upstream", "quality", "colab"),
        "shadow_capable": ("fleet", "lastpage"),
        "policy_max_passes": 1,
        "multi_pass_replay": "experiment_only",
        "colab": {"mode": "explicit_cli", "automatic": False, "requires_budget": True,
                  "default_gpu": "T4",
                  "workloads": ("smoke", "quality"), "account_rotation": False},
        "auto_activated": False,
        "offload": False,
        "process_control": False,
        "numpy_available": find_spec("numpy") is not None,
        "experiments": (
            "crystal", "orthogonal", "merge_sync", "fleet",
            "endocrine", "lastpage", "spore",
        ),
        "cli": "chimera-tp ouroboros bench",
    }
