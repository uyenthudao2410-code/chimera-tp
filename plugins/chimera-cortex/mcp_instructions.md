# Chimera Omega-Spine + Mnemosyne MCP Cheatsheet (`http://127.0.0.1:9780/mcp`)

Always pass an explicit absolute `repo` path. Never rely on implicit CWD.

| Tool | Purpose | Key Args |
| :--- | :--- | :--- |
| `chimera_bootstrap` | 1-call repo orientation + Env Fingerprint + PDF/Doc catalog + Top-K `AKASHIC-RAW` + Hive leases + Swarm Bulletin | `repo` |
| `chimera_xray_batch` | Zero-spawn batched `outline`, `list_files`, `regex_search`, `file_slice`, `git_status`, `surgical_bundle`, **`file_hash`**, **`win_probe`**, **`watch_until`**, **`remote_xray`** (`8ms` `svhome`), **`raw_recall`** (`CAUSAL-RAW-RAG`), **`doc_page`** (lossless PDF/DOCX) | `repo`, `ops` |
| `chimera_surgical_bundle` | C#/Py/JS 2-hop symbol definition + callers/callees + related types + tests (`<= 8 KB`) | `repo`, `symbol`, `hops=2`, `max_bytes=8192` |
| `chimera_atomic_patch` | Transactional multi-file edit with in-RAM syntax gate + auto-rollback | `repo`, `edits` |
| `chimera_commit_verify` | BLAKE2s-cached impacted `dotnet test` / `pytest` / `node --test` inside Iron Cage | `repo`, `changed_files`, `cmd?` |
| `chimera_hive_cortex` | Hive leases, capsules, antibodies, Shadow Tournament, Iron Cage, **`turn_transaction`** (15-to-1 read+patch+verify+rollback), **`blackboard_post`**, **`blackboard_read`**, **`trinity_sync`**, **`oauth_sovereignty_audit`**, **`quota_radar_status`**, **`quota_pacer_check`**, **`trajectory_crystallize`** | `action`, `repo?`, ... |

## Quick Rules (Zero-Loss Raw Bus · Zero-Shell · OAuth Air-Gap · Quota-Cliff Defense)
- **Zero-Lookup Call Pattern:** Call `call_mcp_tool(ServerName="chimera", ToolName="chimera_surgical_bundle", Arguments={"repo":"<abs>","symbol":"<fn>","hops":2})` or `chimera_xray_batch` directly without reading schema `.json` files first.
- **OAuth Air-Gap Diode (Google ToS Section 6):** NEVER invoke `agy` (`agy -p`, `agy acp`) or consumer Antigravity OAuth from Codex, Claude Code, or background scripts. Hand off across agents via **`chimera_hive_cortex(action="blackboard_post")`** (`0` OAuth) or official `GEMINI_API_KEY`.
- **Never** run chained shell commands (`&&`, `|`, `;`, `2>/dev/null`) or serial `Select-String`, `Get-ChildItem`, `Get-Content`, `Get-FileHash`, `--version`, or `ssh svhome` loops — use `chimera_xray_batch`, `chimera_hive_cortex(action="turn_transaction")`, or a single clean read-only command.
- **Recall verbatim history before guessing:** call `raw_recall` (`CAUSAL-RAW-RAG` + `Live Reality Stamp`) across Codex + Antigravity + T3 raw logs.
- **5h Quota-Cliff Radar & Auto-Crystallize:** `HookRouter` monitors sliding 5h tool pressure (`GREEN`/`AMBER`/`RED`) and auto-crystallizes sessions at `80K` chars (`<= 2.2 KB` capsule) before trajectory bloat; check `quota_pacer_check` before spawning workers (`<= 2` concurrent sessions).
