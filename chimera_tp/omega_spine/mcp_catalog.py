"""The shared six-tool catalog, usable before constructing a session or worker."""

from __future__ import annotations

import json
from typing import Any

EAGER_SUPER_TOOLS: list[dict[str, Any]] = [
    {
        "name": "chimera_bootstrap",
        "description": (
            "Inspect tree, Git state, leases, capsules, antibodies and runtime_source_dir."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Repo or session root."},
                "conversation_id": {"type": "string"},
                "agent_id": {"type": "string"},
                "max_entries": {"type": "integer", "default": 40},
            },
            "required": [],
        },
    },
    {
        "name": "chimera_xray_batch",
        "description": (
            "Run up to 40 read-only probes inside repo. Pipe results via $op."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Repo or session root."},
                "ops": {
                    "type": "array",
                    "description": (
                        "{id?, op: outline|ui_map|list_files|regex_search|file_slice|slice_hits|related_tests|"
                        "outline_from|git_status|surgical_bundle|file_hash|win_probe|watch_until|remote_xray|"
                        "raw_recall|doc_page|cas_query|nano_projection(path,detail:summary,query?|focus?), from?, ...}."
                    ),
                    "items": {"type": "object"},
                },
                "conversation_id": {"type": "string"},
                "max_bytes": {"type": "integer", "description": "Reply cap in bytes (7600)."},
                "max_response_bytes": {"type": "integer", "description": "Alias of max_bytes."},
                "bypass_cache": {"type": "boolean", "default": False},
                "include_psychic_trailer": {"type": "boolean", "default": False},
            },
            "required": ["ops"],
        },
    },
    {
        "name": "chimera_surgical_bundle",
        "description": (
            "Find C#/Python/JS definitions, callers, callees, types and tests."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Repo root."},
                "symbol": {"type": "string", "description": "Type or function name."},
                "hops": {"type": "integer", "default": 2},
                "max_bytes": {"type": "integer", "default": 7600},
                "conversation_id": {"type": "string"},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "chimera_atomic_patch",
        "description": (
            "Edit files atomically with pre-write syntax checks and rollback."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Repo root."},
                "edits": {
                    "type": "array",
                    "description": (
                        "Edits: [{path,content}|{path,old,new,replace_all?}|{path,start_line,end_line?,new,anchor_first_line?}|"
                        "{path,delete:true}|{path,regex_sub|line_ops|py_transform}]."
                    ),
                    "items": {"type": "object"},
                },
                "resume_draft_id": {"type": "string", "description": "Draft ID to resume."},
                "override_edits": {"type": "array", "items": {"type": "object"}, "description": "Merge by path on resume."},
                "agent_id": {"type": "string"},
                "conversation_id": {"type": "string"},
                "dry_run": {"type": "boolean", "default": False},
                "auto_verify": {
                    "type": "boolean",
                    "default": False,
                    "description": "Verify patched files immediately.",
                },
                "verify_cmd": {"type": "string", "description": "Command for auto_verify."},
                "verify_timeout_s": {"type": "number", "default": 60},
                "contract_gate": {
                    "type": "string",
                    "default": "advisory",
                    "description": "AST checks: off | advisory | strict (blocks errors).",
                },
            },
            "required": [],
        },
    },
    {
        "name": "chimera_commit_verify",
        "description": (
            "Check syntax and affected tests, run cmd, or execute a parallel jobs DAG."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Repo root."},
                "changed_files": {"type": "array", "items": {"type": "string"}},
                "typecheck": {"type": "boolean"},
                "cmd": {"type": "string"},
                "cacheable": {"type": "boolean", "description": "Opt in only for deterministic local commands."},
                "use_cache": {"type": "boolean", "default": True},
                "jobs": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "[{id, argv|cmd, after?, after_any?, query?, find?, timeout_s?, digest_budget?}]",
                },
                "fail_fast": {"type": "boolean", "default": False},
                "digest_budget": {"type": "integer", "default": 8800},
                "timeout_s": {"type": "number", "default": 60},
                "force": {"type": "boolean", "default": False},
                "auto_traceback_slice": {"type": "boolean", "default": True},
                "strict_svg_gate": {
                    "type": "boolean",
                    "default": False,
                    "description": "Fail on any SVG geometry violation.",
                },
                "conversation_id": {"type": "string"},
            },
            "required": [],
        },
    },
    {
        "name": "chimera_hive_cortex",
        "description": (
            "Run agent_cycle or manage leases, capsules, workers and releases."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "lease",
                        "release",
                        "status",
                        "put_capsule",
                        "recall_capsules",
                        "antibodies",
                        "tournament_run",
                        "cage_status",
                        "release_status",
                        "release_stage",
                        "release_replicate",
                        "blocker_alerts",
                        "context_hygiene",
                        "raw_recall",
                        "raw_ingest",
                        "raw_slice",
                        "warm_repl",
                        "entropy_audit",
                        "raw_arena",
                        "swarm_watchdog",
                        "shell_guard_status",
                        "mnemosyne_genesis",
                        "mnemosyne_record",
                        "mnemosyne_excavate",
                        "guard_cycle",
                        "exocortex_status",
                        "run_pipeline",
                        "codex_scout",
                        "codex_fix",
                        "auto_scout",
                        "verify_shadow",
                        "synapse_status",
                        "vsa_recall",
                        "vsa_record",
                        "vsa_status",
                        "cla_worker",
                        "turn_transaction",
                        "agent_cycle",
                        "quota_radar_status",
                        "quota_pacer_check",
                        "stream_continuation",
                        "trajectory_crystallize",
                        "prompt_hygiene_report",
                        "oauth_sovereignty_audit",
                        "harness_seismograph",
                        "batch_audit",
                        "psychic_trailer_stats",
                        "hook_atp_audit",
                        "quota_auction",
                        "contract_check",
                        "blackboard_post",
                        "blackboard_read",
                        "blackboard_sync",
                        "trinity_sync",
                        "phoenix_pack",
                        "phoenix_reincarnate",
                        "phoenix_claim",
                        "phoenix_status",
                        "lineage_search",
                        "sentinel_status",
                        "sentinel_sync",
                        "overdrive_status",
                        "wire_twin",
                        "organ_status",
                        "organ_recall",
                        "organ_cartridge_query",
                        "organ_pain_check",
                        "organ_seal_sign",
                        "organ_seal_verify",
                        "organ_trinity_drift",
                        "silicon_status",
                        "silicon_evolve",
                        "harness_status",
                        "harness_discover",
                        "harness_exec",
                        "harness_undo",
                        "harness_assimilate",
                        "memory_remember",
                        "memory_recall",
                        "memory_timeline",
                        "memory_supersede",
                        "memory_graph_status",
                        "exorcist_status",
                        "exorcist_enforce",
                        "exorcist_admit",
                        "exorcist_exile",
                        "apex_status",
                        "apex_autopsy",
                        "apex_watch_vaccine",
                        "apex_shadow_verify",
                        "apex_multiverse_race",
                        "apex_phoenix_capture",
                        "apex_phoenix_resurrect",
                        "apex_crystallize_organ",
                        "apex_run_organ",
                        "apex_hardlink_dedup",
                        "apex_radar_claim",
                        "apex_radar_check",
                        "apex_pain_antibody",
                        "apex_broker_route",
                        "tala_dispatch",
                        "scientist_dispatch",
                        "stability_dispatch",
                        "akashic_detox_dryrun",
                        "rem_audit",
                        "terminal_commit",
                        "exec_batch",
                        "exec_batch_stats",
                        "prewarm_batch",
                        "web_digest",
                        "web_digest_stats",
                        "cas_teleport_stats",
                    ],
                },
                "tala_action": {"type": "string"},
                "tala_params": {"type": "object"},
                "scientist_action": {"type": "string"},
                "scientist_params": {"type": "object"},
                "stability_action": {"type": "string"},
                "stability_params": {"type": "object"},
                "mission": {"type": "string"},
                "next_steps": {"type": "array", "items": {"type": "string"}},
                "caller_source": {"type": "string"},
                "spawn_antigravity": {"type": "boolean"},
                "archive_old": {"type": "boolean"},
                "soul_id": {"type": "string"},
                "lineage_id": {"type": "string"},
                "title": {"type": "string"},
                "model": {"type": "string"},
                "project_id": {"type": "string"},
                "environment_id": {"type": "string"},
                "repo": {"type": "string"},
                "agent_id": {"type": "string"},
                "files": {"type": "array", "items": {"type": "string"}},
                "intent": {"type": "string"},
                "ttl_s": {"type": "number"},
                "hard_lock": {"type": "boolean"},
                "rel_path": {"type": "string"},
                "file_sha256": {"type": "string"},
                "symbol": {"type": "string"},
                "summary": {"type": "string"},
                "invariants": {"type": "array", "items": {"type": "string"}},
                "line_range": {"type": "string"},
                "file_hashes": {"type": "object"},
                "query": {"type": "string"},
                "limit": {"type": "integer"},
                "candidates": {"type": "array", "items": {"type": "object"}},
                "oracle_cmd": {"type": "string"},
                "tournament_id": {"type": "string"},
                "promote": {"type": "boolean"},
                "timeout_s": {"type": "number"},
                "sweep": {"type": "boolean"},
                "tier": {"type": "string"},
                "content": {"type": "string"},
                "rationale": {"type": "string"},
                "file_path": {"type": "string"},
                "symbol_sha256": {"type": "string"},
                "source": {"type": "string"},
                "pinned": {"type": "boolean"},
                "supersedes_id": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "max_chars": {"type": "integer"},
                "brain_dir": {"type": "string"},
                "legacy_chimera_dir": {"type": "string"},
                "tquota_requests": {"type": "array", "items": {"type": "object"}},
                "codex_endpoint": {"type": "string"},
                "use_codex_arena": {"type": "boolean"},
                "steps": {"type": "array", "items": {"type": "object"}},
                "on_fail": {"type": "string"},
                "max_result_bytes": {"type": "integer"},
                "task": {"type": "string"},
                "goal": {"enum": ["inspect", "verify", "trial", "review"], "description": "agent_cycle"},
                "previous": {"type": "string", "description": "Prior context_id."},
                "hypothesis": {"type": "string"},
                "test_limit": {"type": "integer"},
                "holdout_cmd": {"type": "string"},
                "mutations": {"type": "array", "items": {"type": "object"}},
                "rounds": {"type": "integer"},
                "symbols": {"type": "array", "items": {"type": "string"}},
                "relay_url": {"type": "string"},
                "target_model": {"type": "string"},
                "tquota_admin_url": {"type": "string"},
                "error_log": {"type": "string"},
                "changed_files": {"type": "array", "items": {"type": "string"}},
                "typecheck": {"type": "boolean"},
                "min_files": {"type": "integer"},
                "min_log_chars": {"type": "integer"},
                "reads": {"type": "array", "items": {"type": "object"}},
                "edits": {"type": "array", "items": {"type": "object"}},
                "dry_run": {"type": "boolean"},
                "verify": {"description": "bool or {cmd?, changed_files?, timeout_s?, force?} for turn_transaction."},
                "rollback_on_verify_fail": {"type": "boolean"},
                "capsule": {"type": "object"},
                "requested_workers": {"type": "integer"},
                "active_workers": {"type": "integer"},
                "conversation_id": {"type": "string"},
                "cid": {"type": "string"},
                "reason": {"type": "string"},
                "topic": {"type": "string"},
                "author_agent": {"type": "string"},
                "origin_node": {"type": "string"},
                "verify_verdict": {"type": "string"},
                "peer_url": {"type": "string"},
                "replicate": {"type": "boolean"},
                "exclude_agent": {"type": "string"},
                "since_seq": {"type": "integer"},
                "ls_address": {"type": "string"},
                "csrf_token": {"type": "string"},
                "runtime_shape": {
                    "type": "string",
                    "description": "put_capsule shape (<=220 chars).",
                },
                "output_tokens": {
                    "type": "integer",
                    "description": "stream_continuation token count.",
                },
                "stream_calls": {
                    "type": "integer",
                    "description": "stream_continuation call count.",
                },
                "turns": {
                    "type": "integer",
                    "description": "stream_continuation turn count.",
                },
                "jobs": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "exec_batch jobs as in chimera_commit_verify.",
                },
                "fail_fast": {"type": "boolean"},
                "digest_budget": {"type": "integer"},
                "url": {"type": "string", "description": "Public HTTP(S) URL for web_digest."},
                "find": {"type": "string", "description": "Regex/text for web_digest or cas_query."},
                "bypass_cache": {"type": "boolean"},
                "use_cache": {"type": "boolean"},
                "force": {"type": "boolean"},
            },
            "required": ["action"],
        },
    },
]


def catalog_reply(request_id: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": EAGER_SUPER_TOOLS}}


def stateless_listing(raw: bytes, headers: Any) -> dict[str, Any] | None:
    """Only ordinary, sessionless discovery can avoid bringing up the execution stack.

    Leave batches, notifications, malformed requests, session headers and large
    messages to the dispatcher. A valid null id is different from a missing id.
    """
    if not raw or len(raw) > 4096 or b"tools/list" not in raw:
        return None
    if headers is not None and (headers.get("Mcp-Session-Id") or headers.get("mcp-session-id")):
        return None
    try:
        item = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    if (not isinstance(item, dict) or item.get("method") != "tools/list"
            or item.get("jsonrpc") != "2.0" or "id" not in item):
        return None
    return catalog_reply(item["id"])
