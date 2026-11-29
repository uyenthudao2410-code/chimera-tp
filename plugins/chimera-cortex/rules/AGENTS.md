# CHIMERA Omega-Spine Routing Rule (Streamable HTTP MCP + Hooks)

When MCP server `chimera` (`http://127.0.0.1:9780/mcp`) is available, route through its 6 Super-Tools instead of serial shell/read loops.

### Zero-Lookup Inline `call_mcp_tool` Signatures (No Schema Read Needed)
Even when `chimera` tools appear under `Lazy:`, invoke `call_mcp_tool(ServerName="chimera", ToolName=..., Arguments=...)` directly on turn 1 using these exact signatures:
- `chimera_surgical_bundle`: `{"repo": "<abs_root>", "symbol": "<ClassOrFunction>", "hops": 2}` (`<= 8 KB`: definition + 2-hop callers/callees + tests — **ALWAYS call BEFORE slicing files `> 800` lines!**)
- `chimera_xray_batch`: `{"repo": "<abs_root>", "ops": [{"op": "outline|regex_search|file_slice|list_files|git_status", "path": "<rel>", "pattern": "<regex>", "start_line": 1, "end_line": 120}]}`
- `chimera_atomic_patch`: `{"repo": "<abs_root>", "edits": [{"path": "<rel>", "old": "...", "new": "..."}], "auto_verify": true}`
- `chimera_commit_verify`: `{"repo": "<abs_root>", "changed_files": ["<rel>"]}`
- `chimera_bootstrap`: `{"repo": "<abs_root>"}`

### Operating Rules
1. **Always pass explicit `repo` path:** Supply the absolute workspace root in `repo` on every tool call so paths never drift to Chimera's runtime install dir.
2. **Never blind-slice `> 800`-line files or spawn PowerShell `Select-String`:** Call `chimera_surgical_bundle` or `chimera_xray_batch` (`outline`/`regex_search`) first, then use native `read_file` with exact `StartLine`/`EndLine`.
3. **Cold-start orientation (`1` call):** Call `chimera_bootstrap(repo=...)` first for repo tree, git status, active Hive leases, Akashic capsules, and Immune Antibodies.
4. **Atomic edits & Iron-Cage verification:** Use `chimera_atomic_patch` (in-RAM C#/Python/JSON/JS syntax gate + rollback) and `chimera_commit_verify` (BLAKE2s-cached impacted tests).
5. **Swarm memory & coordination:** Use `chimera_hive_cortex` (`lease`, `release`, `put_capsule`, `recall_capsules`, `antibodies`, `tournament_run`, `cage_status`) to share verified symbol capsules across Swarm workers and avoid conflicting edits.
