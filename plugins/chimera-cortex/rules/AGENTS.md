# CHIMERA Omega-Spine Routing Rule (Streamable HTTP MCP + Hooks)

When MCP server `chimera` (`http://127.0.0.1:9780/mcp`) is available, route through its 6 Super-Tools instead of serial shell/read loops.

### Zero-Lookup Inline `call_mcp_tool` Signatures (No Schema Read Needed)
Even when `chimera` tools appear under `Lazy:`, invoke `call_mcp_tool(ServerName="chimera", ToolName=..., Arguments=...)` directly on turn 1 using these exact signatures:
- `chimera_surgical_bundle`: `{"repo": "<abs_root>", "symbol": "<ClassOrFunction>", "hops": 2}` (`<= 8 KB`: definition + 2-hop callers/callees + tests — **ALWAYS call BEFORE slicing files `> 800` lines!**)
- `chimera_xray_batch`: `{"repo": "<abs_root>", "ops": [{"op": "outline|regex_search|file_slice|list_files|git_status", "path": "<rel>", "pattern": "<regex>", "start_line": 1, "end_line": 120}]}`
- `chimera_atomic_patch`: `{"repo": "<abs_root>", "edits": [{"path": "<rel>", "old": "...", "new": "..."}], "auto_verify": true}`
- `chimera_commit_verify`: `{"repo": "<abs_root>", "changed_files": ["<rel>"]}`
- `chimera_bootstrap`: `{"repo": "<abs_root>"}`
- `chimera_hive_cortex` (`turn_transaction`): `{"action": "turn_transaction", "repo": "<abs_root>", "reads": [...], "edits": [...], "verify": true, "rollback_on_verify_fail": true}` (collapses 5-15 read/edit/verify calls into **1 MCP call**)

### Operating Rules
1. **Always pass explicit `repo` path:** Supply the absolute workspace root in `repo` on every tool call so paths never drift to Chimera's runtime install dir.
2. **Never blind-slice `> 800`-line files or spawn chained shell commands (`&&`, `|`, `;`, `2>/dev/null`):** Call `chimera_surgical_bundle` or `chimera_xray_batch` (`outline`/`regex_search`) first, or use a single clean read-only command.
3. **Cold-start orientation (`1` call):** Call `chimera_bootstrap(repo=...)` first for repo tree, git status, active Hive leases, Akashic capsules, Immune Antibodies, and live 5h `quota_radar`.
4. **Atomic edits & Iron-Cage verification:** Use `chimera_atomic_patch` (in-RAM C#/Python/JSON/JS syntax gate + rollback), `chimera_commit_verify` (BLAKE2s-cached impacted tests), or `chimera_hive_cortex(action="turn_transaction")`.
5. **Swarm memory, OAuth Air-Gap & Quota-Cliff pacing:** Never invoke `agy` (`agy -p`, `agy acp`) or consumer Antigravity OAuth from external agents/scripts; hand off across Codex <-> Antigravity <-> `svhome` via `chimera_hive_cortex` (`blackboard_post`, `blackboard_read`, `trinity_sync`, `oauth_sovereignty_audit`, `quota_radar_status`, `quota_pacer_check`, `trajectory_crystallize`, `lease`, `put_capsule`, `recall_capsules`).
