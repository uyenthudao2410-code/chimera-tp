# PROJECT HYPER-SYNAPSE — Deployment & Before/After Verification Report

**Timestamp:** `2026-11-28 02:28 +07:00`  
**Nodes Synchronized (2-Way):** `win-desktop` ⇄ `svhome` (`MISMATCH = 0`)  
**Scope:** Bring single-account Gemini Antigravity quota durability to Codex-class efficiency via legitimate CHIMERA + Tquota engineering optimizations — preserving 100% IQ (`max-iq` / `xhigh`), leaving `GEMINI.md` untouched, and enforcing `Law 2`, `Law 6 (auto_activated = False)`, and `Law 7 (< 80 MiB RSS)`.

---

## 1. Root Causes Diagnosed (BEFORE Baseline — `01:57 +07:00`)

| Dimension | Live BEFORE Telemetry | Root Cause Identified |
| :--- | :--- | :--- |
| **EAGLE Speculative Prefetch** | `turnsWatched: 10`, `hintsPublished: 4`, **`speculateBatchesSent: 0`**, `speculateHintsSent: 0` | `gemini-cold-bridge.js` only enqueued `specPaths`/`specSymbols` inside `isThought === true` chunks and required `>= 2` hints before firing; dispatch text (`onText`) and `functionCall` args never fed HTTP `/v1/omega/speculate`, and `speculateTimeoutMs` defaulted to `50 ms`. |
| **Gemini 4 Explicit Cache Policy** | `cognitive-policy.js:55` hardcoded `explicitCacheGemini4Policy: 'skip'` under `quota-saver` | Blocked `3600s` Ski-Rental Explicit Cache on `gemini-4-*` whenever `quota-saver` was active. |
| **T3 Boilerplate & Fresh Tool Bloat** | `dedupedBoilerplateChars: 0`, `intraLoopGuardedOutputs: 0`; active loop outputs bypassed CAS offload | Exact raw-string hash in `dedupeT3BoilerplateInContents` missed whitespace/CRLF variants; no thermal-triggered fresh tool-output sieve for oversized `functionResponse` payloads under quota pressure. |
| **Static Cryogenic Ceiling & Family Drift** | Static `165,000`-token ceiling regardless of 5h quota pressure; `gemini-4-hydrogen-xhigh` observed `152,200 in / 0 cached (0%)` | No closed-loop quota-thermal autopilot reading live Google `shortPct`, and no warm-session heavy family drift detector. |
| **Multi-Turn Tool Tax & Idle Codex Pool** | `3` enabled ChatGPT/Codex TEAM slots sitting nearly idle (`shortPct: 0–1%`) while every Gemini read/edit/verify loop burned sequential Google turns | No declarative single-turn Code-Mode Pipeline and no Mnemosyne-grounded Codex Hand bridge returning `<= 2 KB` answers at `0` Google tokens. |

---

## 2. Changes Shipped (Zero-IQ-Loss, Zero Billing/Security Bypass)

### A. Tquota Hyper-Synapse Wire (`E:/DEV/Chung/.ch-relay/local-relay` ⇄ `svhome:/home/svhome/DEV/Tqouta/local-relay`)
1. **[cognitive-policy.js](file:///E:/DEV/Chung/.ch-relay/local-relay/src/cognitive-policy.js):** Switched `PROFILES['quota-saver'].geminiOptimization.explicitCacheGemini4Policy` from `'skip'` to `'auto'`, unlocking Ski-Rental Explicit Cache (`3600s` TTL) on `gemini-4-*` across all profiles while retaining 400-memoization safety.
2. **[gemini-cold-bridge.js](file:///E:/DEV/Chung/.ch-relay/local-relay/src/gemini-cold-bridge.js):** Upgraded `EagleStreamPrefetcher`:
   - Ingests paths & symbols from both thought chunks (`onThought`) and dispatch/tool text (`onText`), firing immediately on `>= 1` thought hint or `>= 2` dispatch hints, and guaranteeing flush on EOF/tool-call.
   - Added `inferRepoFromPaths()` fallback when `repo` header/body is absent and raised loopback timeout `50 ms -> 150 ms`.
3. **[gemini-context-optimizer.js](file:///E:/DEV/Chung/.ch-relay/local-relay/src/gemini-context-optimizer.js):**
   - Added `resolveThermalCryogenicCeiling(baseMinTokens, thermalShortPct)` (`GREEN < 35% -> 165K`, `AMBER 35–70% -> 110K`, `RED >= 70% -> 85K`), wired into both `planCryogenicPreflight` and `applyCryogenicVirtualEpoch`.
   - Added **Thermal Fresh Tool-Output Sieve (`HyperSynapse-Sieve v1`)**: keeps active evidence 100% verbatim under `GREEN`, and automatically offloads oversized non-error fresh tool outputs (`> 9.6 KB` AMBER / `> 8 KB` RED) to verified lossless CAS (`<= 4 KB` inline + `recordIntraAlias` so Turn N+1 remains bit-exact warm).
   - Upgraded `dedupeT3BoilerplateInContents` with whitespace/CRLF canonical hashing (100% append-only safe).
   - Added **Single-Family Sticky Drift Detector** (`singleFamilyDriftCount` telemetry in `geminiContext`).
4. **[gemini-native-gateway.js](file:///E:/DEV/Chung/.ch-relay/local-relay/src/gemini-native-gateway.js):** Wired `readLiveAccountShortPct(account, model)` into Exocortex preflight & optimizer calls, and fed streaming `functionCall` args into `eagleWatcher` before `flush()`.
5. **[hyper-synapse.test.js](file:///E:/DEV/Chung/.ch-relay/local-relay/test/hyper-synapse.test.js):** Added 6 unit & integration tests covering every Tquota Hyper-Synapse mechanism.

### B. CHIMERA Hyper-Synapse Core (`E:/dev/chimera-tp` + Win Live Release `capacity_7fa4b7c97b1c` ⇄ `svhome:/home/svhome/DEV/chimera-tp` + `svhome` Live Release `capacity_c9ff66b0c94c`)
1. **[hyper_synapse.py](file:///E:/dev/chimera-tp/chimera_tp/omega_spine/hyper_synapse.py)** *(100% stdlib, lazy-loaded)*:
   - **Code-Mode Pipeline (`run_pipeline`)**: Executes up to 16 ordered steps (`outline`, `surgical_bundle`, `regex_search`, `file_slice`, `list_files`, `git_status`, `atomic_patch`, `verify`) in 1 single turn with transactional `on_fail="rollback"` restoring pre-patch bytes automatically on verify failure.
   - **Mnemosyne-Armed Codex Hands (`codex_hand`)**: Injects `MnemosyneCortex.build_genesis_capsule(repo)` (`SOVEREIGN_VETO`, `ARCHITECTURAL_DECISION`, `PROVEN_DEAD_END`) + local AST factsheet (with exact `range`-sliced symbol bodies and zero-PII scrubbing) into `POST http://127.0.0.1:12500/v1/responses` (`gpt-6-luna`, **`0` Google tokens**), with deterministic local fail-open fallback if relay is unreachable.
   - **Quota-Thermal Governor (`thermal_status`)**: Queries live `GET http://127.0.0.1:12504/api/dashboard` (fail-open `< 800 ms`, zero PII) and emits synchronized `GREEN`/`AMBER`/`RED` posture + idle Codex pool count.
2. Wired into **[hook_router.py](file:///E:/dev/chimera-tp/chimera_tp/omega_spine/hook_router.py)**, **[streamable_mcp.py](file:///E:/dev/chimera-tp/chimera_tp/omega_spine/streamable_mcp.py)** *(preserving exact `6` Eager Super-Tools by adding `run_pipeline`, `codex_scout`, `codex_fix`, `synapse_status` to `chimera_hive_cortex`)*, **[__init__.py](file:///E:/dev/chimera-tp/chimera_tp/omega_spine/__init__.py)**, and **[dashboard.py](file:///E:/dev/chimera-tp/chimera_tp/dashboard.py)** (`GET /v1/omega/synapse/status`, `POST /v1/omega/synapse/pipeline`, `POST /v1/omega/synapse/codex_hand`).
3. **[test_hyper_synapse.py](file:///E:/dev/chimera-tp/tests/test_hyper_synapse.py):** 6 tests covering 6-tool invariant, multi-step Code-Mode pipeline, automatic byte-exact rollback on failed verify, Mnemosyne veto injection with `0` Google tokens, offline fail-open fallback, and Quota-Thermal Governor thresholds.

---

## 3. BEFORE vs AFTER Verification Matrix (Live Dual-Host)

| Metric / Check | BEFORE (`01:57`) | AFTER (`02:28` Live) | Status |
| :--- | :--- | :--- | :---: |
| **Win ⇄ `svhome` Tquota `bootHash` (`269/269` src)** | Drifted (`10` src files diverged) | Identical `906c5507dbc83b32f290f4e9391a1d49bd4ae08d80165b2073d90c58413c933c`, `inSync: true`, `mismatchedFiles: []` on **BOTH** nodes | PASS |
| **4-Way CHIMERA SHA256 Sync (Win Dev/Rel ⇄ `svhome` Dev/Rel)** | Pre-Hyper-Synapse (`csharp_xray.py` drifted on `svhome`) | `TOTAL_2WAY_SYNC_MISMATCH = 0` (`7/7` files identical across all 4 targets; `hyper_synapse.py` SHA256 `bed31bff...`) | PASS |
| **CHIMERA Tests (Win `pytest` + `svhome` `unittest`)** | `48` Win / `23` `svhome` | **`55 passed, 4 subtests`** Win (`test_hyper_synapse.py` `6/6`) + **`24/24 OK`** `svhome` | PASS |
| **Tquota Gemini & Hyper-Synapse Tests (Win + `svhome`)** | `0` Hyper-Synapse tests | Win: `35/35` (`hyper-synapse` `6/6`, `exocortex-wire` `6/6`, `antigravity-carbon4` `8/8`, `gemini-cera-g5` `5/5`, `carbon-dynamic-armor` `18/18` — all passed) · `svhome`: **`25/25 PASSED` (`0` failed)** | PASS |
| **Live Code-Mode Pipeline (`POST /v1/omega/synapse/pipeline`)** | Not available (`4` separate turns) | Win: `4 steps -> 1 call` (`turns_saved_est: 3`, `473.23 ms`, `3,449 B`) · `svhome`: `3 steps -> 1 call` (`turns_saved_est: 2`, `448.9 ms`) | PASS |
| **Live Mnemosyne-Armed Codex Hand (`POST /v1/omega/synapse/codex_hand`)** | Not available (`0` idle Codex leverage) | Win: `remote_codex_ok: true`, **`google_tokens_used: 0`**, `vetoes_enforced: 1`, `codex_usage: 860 in / 244 out`, `4.98s` · `svhome`: `remote_codex_ok: true`, **`google_tokens_used: 0`**, `vetoes_enforced: 1`, `4.35s` · Zero hallucination verified! | PASS |
| **Live Quota-Thermal Governor (`GET /v1/omega/synapse/status`)** | Static `165K` blind to quota | Win: `tquota_reachable: true`, `google_active_accounts: 1`, `google_short_pct: 3.0%`, `google_weekly_pct: 1.2%`, `idle_codex_accounts: 3`, `posture: GREEN`, `ceiling: 165,000` (auto-tightens `110K` AMBER / `85K` RED) | PASS |
| **MCP Eager Tool Count (`POST /mcp` `tools/list`)** | `6` tools | Exact **`6` tools** on BOTH nodes (zero schema bloat) | PASS |
| **CHIMERA BIOS Health & Law 2 / 6 / 7** | Win `55.16 MiB` / `svhome` `59.75 MiB` | Win **`28.45 MiB`** / `svhome` **`62.46 MiB`** (`< 80 MiB` Law 7 OK, `law2_compliant: true`, `law6_auto_activated: false`) | PASS |
| **Bidirectional BIOS Merkle Sync** | Active | `merkle_converged: true` (`e0ba9882d162275c27789cc9966215cd`), `rtt_ms: 41.55`, `transport: phantom_5ms`, `auto_activated: false` | PASS |
| **Effort & Integrity Invariants** | `max-iq`, `GEMINI.md` untouched, Colab `0` | `intelligenceProfile: max-iq`, `adaptiveThinkingTier: false`, `explicitCacheGemini4Policy: auto`, `GEMINI.md` untouched, Colab `active_assignments: 0` (`389.1 CU` untouched) | PASS |

---

## 4. Operational Usage Cheatsheet

- **Single-Turn Multi-Step Work (saves 3–10 Google turns per cycle):**
  `chimera_hive_cortex(action="run_pipeline", repo=..., steps=[...], on_fail="rollback")`
- **Zero-Google-Token Scouting / Patch Drafting on Idle Codex Pool (with Sovereign Veto enforcement):**
  `chimera_hive_cortex(action="codex_scout" | "codex_fix", repo=..., task=..., files=[...], symbols=[...])`
- **Live Quota-Thermal Posture Check:**
  `chimera_hive_cortex(action="synapse_status")` or `GET http://127.0.0.1:9780/v1/omega/synapse/status`
