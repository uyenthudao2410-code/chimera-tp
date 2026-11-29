# PROJECT EXOCORTEX — End-to-End Verification, Dual-Host Deployment & BEFORE/AFTER Report

- **Date:** 2026-11-27
- **Verifier & Deployer:** `exocortex-verifier` (independent verification, real transcript excavation, Win <-> `svhome` sync/deploy, live dual-host telemetry proof)
- **Swarm Contributors:** `mnemosyne-cortex`, `hook-exocortex`, `tquota-exocortex`
- **Hard Invariants Verified:**
  - **Law 2 (Zero-Choke):** `law2_compliant = true`
  - **Law 6 (Shadow Gate):** `auto_activated = false` on BIOS, `bios sync`, and `OUROBOROS-GUARD` shadow cycle on both hosts
  - **Law 7 (Zero-Weight Ceiling `< 80 MiB` RSS):** Win `45.21 MiB` (`< 80`), `svhome` `77.70 MiB` (`< 80`), 100% Python stdlib, lazy-loaded organs (`10` organs)
  - **Max-IQ Effort Lock:** `astraMinEffort = "max"`, `astraMaxEffort = "max"`, `solMinEffort = "max"`, `dynamicEffort = false`, `adaptiveMicroToolEffort = false` on both hosts
  - **Zero-PII / Privacy Hygiene:** `emails = 0`, `secrets = 0`, `non_loopback_ipv4 = 0` across `~/.chimera/mnemosyne.sqlite` and this report
  - **Colab Discipline:** `Active assignments: 0` (`2349.08 compute units`, `0.00/hr`)

---

## 1. Executive Summary

Project EXOCORTEX upgrades both **CHIMERA (`:9780`)** and **Tquota (`:12500` / `:12504`)** across `win-desktop` and `svhome` from passive/unwired subsystems into a unified, cache-safe, living exocortex:

1. **`CHIMERA-MNEMOSYNE` + 4D `OUROBOROS-GUARD` (`mnemosyne-cortex`):**
   - 5-tier continuous SQLite WAL knowledge graph (`SOVEREIGN_VETO`, `ARCHITECTURAL_DECISION`, `PROVEN_DEAD_END`, `CAUSAL_CHAIN`, `EPISODIC_TRACE`) with bi-temporal superseding, `symbol_sha256` code-bound invalidation (`needs_reverify`), GUARD directional memory regret, and strict PII/secret/non-loopback IPv4 scrubbing.
   - Real zero-Google-token excavation over 90 Antigravity brain conversations + `~/.chimera` legacy SQLite migration yielded **61 active memories** (`12 SOVEREIGN_VETO`, `3 ARCHITECTURAL_DECISION`, `18 PROVEN_DEAD_END`, `28 CAUSAL_CHAIN`) across **92 excavated session records** with **0 PII/secret/IP leaks**, generating a **2,163-char (`<= 2,400`)** Slot A Genesis Capsule.
   - 4D `OUROBOROS-GUARD` shadow evolution cycle (`auto_activated = false`), 3-stage reflex crystallization (never mutating `GEMINI.md`), and organ utilization audit.

2. **Transparent Native-Tool Hijacking, Speculative Cache & Exocortex Wiring (`hook-exocortex`):**
   - Bounded LRU `SpeculativeCache(max_entries=64, ttl_s=45.0)` fed by `POST /v1/omega/speculate` from Tquota's EAGLE thought-stream watcher.
   - 2-Slot Cache-Safe Injection: **Slot A** injects `[MNEMOSYNE GENESIS CAPSULE]` ONCE on Turn 0 of a fresh `conversationId`, while **Zero-Drift `PreInvocation`** injects `0` tokens on routine subsequent turns (`Turn 2` verified `0` injects). **Slot B** appends compact `[MNEMOSYNE WHISPER]` on `PostToolUse(read_file)` alongside organic `AkashicCortex` symbol-capsule population (`capsule_count: 0 -> 1` on first read) and synchronous `< 50 ms` inline syntax checks + `mark_stale_for_file` on edits.
   - Full HTTP routes (`/v1/omega/mnemosyne/*`, `/v1/omega/guard/*`, `/v1/omega/speculate`, `/v1/omega/exocortex/status`, `/v1/omega/hooks/*`) and MCP extensions (still exactly `6` Eager Super-Tools; added `chimera_hive_cortex` Exocortex actions + `chimera_atomic_patch(auto_verify=True)`).

3. **Tquota Exocortex Wire Engine (`tquota-exocortex`):**
   - **D1 Empty-Thinking EOF Recovery:** Emits a synthetic visible SSE recovery frame before `[DONE]` when streaming ends with `thoughtChars > 0 && visibleTextChars === 0 && toolCallCount === 0`, tracking `emptyThinkingRecoveries` and `streamDiagnostics.syntheticEventCount` while preserving `receivedEventCount === forwardedEventCount` parity (regression in `test/antigravity-observability.test.js` caught during independent verification and resolved prior to sync).
   - **D2 Unlicensed `#3501` 403 Slot Guard:** 6h account/family cooldown + pool skip + immediate rotation on Google `#3501`; live unlicensed slot `antigravity-mwvzywdc-rwwj` confirmed `enabled: false`, while healthy Ultra slot `antigravity-mwq0x0kv-rqdk` and all 5 ChatGPT TEAM accounts remain `enabled: true` / `status: "ok"`.
   - **D3 Exocortex Optimization Defaults & T3-Boilerplate Deduper:** Activated all 8 Exocortex optimization flags on both hosts (`nexusPhantomPrefix`, `nexusUniversalAnchorMutate`, `compactToolSchemas`, `coldCompactHistoricalImages`, `allowVerifiedLocalCasOffload`, `dedupeT3Boilerplate`, `cryogenicEpochEnabled`, `mnemosyneGenesisEnabled`), with append-only safe `<t3_code_instructions>` deduplication (`dedupedBoilerplateChars`).
   - **D4 165K Cryogenic Virtual Epoch & Turn-0 Mnemosyne Genesis Bridge:** Fail-open `< 25 ms` Turn-0 Genesis fetch and `< 15 ms` 165K pre-cliff epoch collapsing stale middle turns into CAS tombstones + optional idle-Codex summary (`0` Google tokens) while preserving the last `>= 4` turns and valid `thoughtSignature`s.
   - **D5 EAGLE Speculative Pre-Execution Feed:** Scans streaming `thought` chunks for file paths/symbols and fires `<= 1` non-blocking `POST http://127.0.0.1:9780/v1/omega/speculate` batch/turn (`<= 6` hints, `50 ms` timeout, fail-open) alongside the NIXL mmap ring.

---

## 2. BEFORE vs AFTER Live Dual-Host Telemetry

| Metric / Endpoint | Win BEFORE | Win AFTER | `svhome` BEFORE | `svhome` AFTER | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **CHIMERA BIOS Organs / Law 7 RSS** | `10` organs / `56.57 MiB` | `10` organs / **`45.21 MiB`** (`< 80`) | `10` organs / `58.18 MiB` | `10` organs / **`77.70 MiB`** (`< 80`) | PASS |
| **CHIMERA Law 6 (`auto_activated`)** | `false` | `false` | `false` | `false` | PASS |
| **`GET /v1/omega/mnemosyne/status`** | `HTTP 404` | **`200 OK`** (`61` mems, `92` sessions) | `HTTP 404` | **`200 OK`** (`61` mems, `92` sessions) | PASS |
| **Mnemosyne Tiers (`Veto / Dec / Dead / Causal`)** | `0 / 0 / 0 / 0` | **`12 / 3 / 18 / 28`** | `0 / 0 / 0 / 0` | **`12 / 3 / 18 / 28`** | PASS |
| **`GET /v1/omega/mnemosyne/genesis`** | `HTTP 404` | **`200 OK`**, `2163` chars (`<= 2400`) | `HTTP 404` | **`200 OK`**, `2163` chars (`<= 2400`) | PASS |
| **`AkashicCortex` `capsule_count`** | `0` | **`1`** (organic on `read_file`) | `0` | **`1`** (organic on `read_file`) | PASS |
| **Hook `raw_tool_captures` / `raw_whispers`** | `0` / `0` | **`2` / `1`** (`24.66 ms` live hook) | `0` / `0` | **`1` / `1`** (live Slot B whisper) | PASS |
| **`POST /v1/omega/speculate` Prefetches / Hits** | Absent (`null`) | **`5` prefetches / `1` hit (`100%`)** | Absent (`null`) | **`5` prefetches / `1` hit (`100%`)** | PASS |
| **2-Slot Zero-Drift (`Turn 0` vs `Turn 2` injects)** | Legacy (`3` injects) | **`Turn 0 = 1` / `Turn 2 = 0`** | Legacy (`0`) | **`Turn 0 = 1` / `Turn 2 = 0`** | PASS |
| **`POST /v1/omega/guard/cycle`** | `HTTP 404` | **`200 OK`**, `auto_activated: false` | `HTTP 404` | **`200 OK`**, `auto_activated: false` | PASS |
| **`POST /mcp` (Tools & `exocortex_status`)** | `6` tools (no Exocortex) | **`200 OK`**, `6` tools, `isError: false` | `6` tools (no Exocortex) | **`200 OK`**, `6` tools, `isError: false` | PASS |
| **`chimera_tp bios sync` Merkle Convergence** | Pre-Exocortex | **`merkle_converged: true`** (`68.69 ms`, root `abf4aa6e621d58192f2d2f595514a206`) | Peer converged | **`merkle_converged: true`** | PASS |
| **`OvermindCortex.canary_ship_check(1.5s)`** | — | **`ok: true`**, `PHANTOM_5MS_DIRECT` (`5.72 ms` RTT, `tx_delta_bytes: 0`, `dlp_clean: true`) | Peer `crdt_synced: true` | **`ok: true`** | PASS |
| **Tquota `bootHash` (`runtimeSourceSync`)** | `9d249e4b...4347` | **`b38b32b0...c48e`** (`inSync: true`, `268/268`) | `9d249e4b...4347` | **`b38b32b0...c48e`** (`inSync: true`, `268/268`) | PARITY |
| **Tquota Exocortex Active Flags (8 flags)** | `0/8` active (`3` persisted `false`, `5` absent) | **`8/8 true`** | `0/8` active | **`8/8 true`** | PASS |
| **Tquota New Exocortex Telemetry Counters** | Absent | All live (`emptyThinkingRecoveries`, `dedupedBoilerplateChars`, `cryogenicEpochs`, `cryogenicSavedTokens`, `genesisInjections`, `unlicensed3501Guards`, `eagleSpeculate`) | Absent | All live (`eagleSpeculate.enabled: true`) | PASS |
| **Tquota `#3501` Unlicensed Slot Guard** | Unguarded | `antigravity-mwvzywdc-rwwj` **`enabled: false`**; `antigravity-mwq0x0kv-rqdk` + 5 ChatGPT TEAM **`enabled: true` (`ok`)** | 5 ChatGPT TEAM `ok` | 5 ChatGPT TEAM **`enabled: true` (`ok`)** | PASS |
| **Tquota Effort Invariants (`astra`/`sol`)** | `max` / `max` / `max` | **`max` / `max` / `max`** (unchanged) | `max` / `max` / `max` | **`max` / `max` / `max`** (unchanged) | PASS |

---

## 3. Verification & Test Suite Proof

### 3.1 Independent Regression Catch & Resolution
During full-suite verification on Win, `exocortex-verifier` ran an A/B comparison against pre-edit `svhome` and caught 1 new regression in `test/antigravity-observability.test.js:73-90` (`SSE records actual source waiting, preserves payload and reports missing usage fields`, where D1 synthetic recovery incremented upstream `forwardedEventCount` from `2` to `3` while `receivedEventCount` was `2`). Reported to `@tquota-exocortex` (#24); fixed in `src/gemini-native-gateway.js` (#25) by tracking synthetic frames under `streamDiagnostics.syntheticEventCount` while preserving upstream `receivedEventCount === forwardedEventCount`.

### 3.2 Final Passing Test Counts (Win & `svhome`)

| Suite | Host | Command / Scope | Result |
| :--- | :--- | :--- | :--- |
| **CHIMERA Exocortex + Omega-Spine** | Win | `pytest -q tests/test_exocortex_mnemosyne_guard.py tests/test_exocortex_hooks_wire.py tests/test_omega_spine_release_conductor.py tests/test_omega_spine_mcp_hooks.py tests/test_omega_spine_csharp_akashic.py tests/test_omega_spine_native_hook.py` | **44 passed, 0 failed** (`27.76s`) |
| **CHIMERA Exocortex + Omega-Spine** | `svhome` | `python3 -m unittest` (4 suites: `30/30 passed`) + stdlib runner on `tests/test_exocortex_mnemosyne_guard.py` (`9/9 passed`) | **39 passed, 0 failed** |
| **Tquota Exocortex + Gemini + Antigravity + Prefix + Observability** | Win | `node --test` across 23 suites (`test/exocortex-wire.test.js`, `test/antigravity-observability.test.js`, `test/antigravity-entitlement-pool.test.js`, `test/antigravity-runtime.test.js`, `test/antigravity-sse-contract-20261117.test.js`, `test/antigravity-carbon4-gateway-and-cliff.test.js`, `test/antigravity-account-pin.test.js`, `test/antigravity-native-account-pin.test.js`, `test/gemini-*.test.js`, `test/omega-spine-incremental-prep.test.js`, `test/frozen-prefix-methodology.test.js`, `test/responses-prefix.test.js`) | **163 passed, 0 failed** (`5.31s`) |
| **Tquota Exocortex + Gemini + Antigravity + Prefix + Observability** | `svhome` | `TMPDIR=/home/svhome/.tquota-test-tmp node --test --test-concurrency=1` across exact same 23 suites | **163 passed, 0 failed** (`40.09s`) |

---

## 4. Real 90-Conversation Excavation & Independent Privacy Audit

Executed `python E:\dev\chimera-tp\scripts\excavate_mnemosyne.py --brain-dir "...\antigravity-acp\brain" --json` against live Antigravity transcripts and `~/.chimera`:

- **Sessions Scanned / Excavated:** `90` live Antigravity conversations (`92` total records in `excavated_sessions` including legacy migrations), `>= 50` requirement satisfied.
- **Legacy Migration:** `18` legacy records migrated from `~/.chimera/*.sqlite`.
- **Memories Stored (`~/.chimera/mnemosyne.sqlite`, `122,880 bytes`):** `61` active memories (`64` deduplicated):
  - `SOVEREIGN_VETO`: **12**
  - `ARCHITECTURAL_DECISION`: **3**
  - `PROVEN_DEAD_END`: **18**
  - `CAUSAL_CHAIN`: **28**
  - `EPISODIC_TRACE`: **0**
- **SQLite Backup & Sync:** Created WAL-consistent snapshot via Python `sqlite3.Connection.backup()` (`PRAGMA integrity_check = ok`), staged via disk `.tar.gz` + `scp -O` into `/home/svhome/.exocortex-sync/` (zero `/tmp` writes on `svhome`), and deployed cleanly into `/home/svhome/.chimera/mnemosyne.sqlite` while `chimera-hyper-daemon.service` was stopped.
- **Independent Full-Table Privacy Audit (`memories`, `excavated_sessions`, `memory_regret_log`):**
  - Personal emails: **`0`**
  - API keys / JWTs / Bearer tokens / secrets: **`0`**
  - Non-loopback IPv4 addresses: **`0`**

---

## 5. Dual-Node File Parity Verification (`MISMATCH=0`)

All transfers used disk `.tar.gz` archives + `scp -O` staged in `/home/svhome/.exocortex-sync/` (never `tar | ssh` on PS5.1, never `/tmp` on `svhome`). Byte-for-byte SHA-256 verification across all 4 CHIMERA locations and both Tquota installations:

| Sync Pair | Scope Checked | Mismatches |
| :--- | :--- | :--- |
| `E:\dev\chimera-tp` <-> `C:\Users\Admin\AppData\Local\chimera\releases\bios_13f684d79832` | `149` `chimera_tp/**/*.py` files | **`MISMATCH=0`** |
| `E:\dev\chimera-tp` <-> `svhome:/home/svhome/DEV/chimera-tp` | `152` files (`chimera_tp/**/*.py` + `scripts/excavate_mnemosyne.py` + `tests/test_exocortex_*.py`) | **`MISMATCH=0`** |
| `E:\dev\chimera-tp` <-> `svhome:/home/svhome/.local/share/chimera/releases/bios_13f684d79832` | `149` `chimera_tp/**/*.py` files | **`MISMATCH=0`** |
| `E:\DEV\Chung\.ch-relay\local-relay` <-> `svhome:/home/svhome/DEV/Tqouta/local-relay` | `271` files (`268` `src/**/*.js` + `3` Exocortex/updated tests) | **`MISMATCH=0`** |
| `E:\dev\chimera-tp\docs\reports\PROJECT_EXOCORTEX_REPORT.md` <-> `svhome:/home/svhome/DEV/chimera-tp/docs/reports/PROJECT_EXOCORTEX_REPORT.md` | Final report markdown | **`MISMATCH=0`** |

### Key Exocortex Files Shipped
- **CHIMERA (`E:\dev\chimera-tp`):**
  - `chimera_tp/omega_spine/mnemosyne_cortex.py` (NEW)
  - `chimera_tp/omega_spine/guard_evolver.py` (NEW)
  - `chimera_tp/omega_spine/hook_router.py`
  - `chimera_tp/omega_spine/streamable_mcp.py`
  - `chimera_tp/omega_spine/__init__.py`
  - `chimera_tp/dashboard.py`
  - `scripts/excavate_mnemosyne.py` (NEW)
  - `tests/test_exocortex_mnemosyne_guard.py` (NEW)
  - `tests/test_exocortex_hooks_wire.py` (NEW)
- **Tquota (`E:\DEV\Chung\.ch-relay\local-relay`):**
  - `src/antigravity-entitlement.js`
  - `src/antigravity-runtime.js`
  - `src/config.js`
  - `src/gemini-cold-bridge.js`
  - `src/gemini-context-optimizer.js`
  - `src/gemini-native-gateway.js`
  - `src/gemini-nexus.js`
  - `src/server.js`
  - `test/exocortex-wire.test.js` (NEW)
  - `test/gemini-nexus-20261127.test.js`
  - `test/gemini-transport-and-quota-breakthrough-20261122.test.js`
