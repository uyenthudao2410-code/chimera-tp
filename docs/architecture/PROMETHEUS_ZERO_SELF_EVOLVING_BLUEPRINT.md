# PROJECT PROMETHEUS-ZERO — Pure Gemini + CHIMERA + TQuota Self-Evolving Paradigm Blueprint (0% Codex Dependency)

**Date:** `2026-11-28`  
**Status:** Saved Architectural Blueprint (Zero Codex Dependency — Pure Gemini + CHIMERA + TQuota + `svhome` GPU + `Colab 389 CU`)  
**Immutable Safety & Integrity Genome Locks:**
- `GEMINI.md` on disk: **IMMUTABLE** (never edited or deleted)
- Reasoning effort: **NEVER downgraded** (`effort_mutation_allowed = false`, `xhigh`/`max` intact on all cognitive turns)
- CHIMERA Law 6: **Shadow-verified / gated promotion** (`auto_activated = false` for structural changes until sandbox-proven; automatic `< 5 ms` rollback on any quality regression `> 2%`)
- CHIMERA Law 7: **Zero-Weight daemon RSS `< 80 MiB`**
- Zero billing/security/access-control bypasses; zero PII/secrets/non-loopback IPv4 anywhere.

---

## 1. Fundamental Quota Physics (0% Codex)

$$\text{QuotaBurn}_{\text{task}} = \sum_{t=1}^{N_{\text{turns}}} \Big(0.1\times \text{Input}_{\text{cached},t} + 1.0\times \text{Input}_{\text{uncached},t} + (5\text{–}8)\times (\text{Output}_t + \text{Reasoning}_t)\Big)$$

Live measurements (`2026-11-28 10:16`) prove input compression alone hits a ceiling once context drops from `173.7K -> 38.8K`:
- **Output + Reasoning multiplier (`7,225` output / `4,952` reasoning tokens on 1 turn)** dominates remaining burn.
- **Turn multiplication ($N_{\text{turns}} = 8\text{–}15$ turns/task)** wakes up a frontier reasoning model (`Gemini 4 Neon xhigh`) as a linear `while`-loop CPU for trivial reads, typos, retries, and sync commands.
- **Warm prefix breakage (`warmPrefixHits = 0`)** forces repeated uncached billing (`10x` penalty) whenever any dynamic byte drifts or pauses exceed Google's 5-minute implicit TTL.

---

## 2. Part I — Pure Gemini + CHIMERA + TQuota Engineering Core (Level 2: `5x–7x`)

1. **Binary Cache-Cliff Immune System & Ski-Rental Explicit Cache (`v1beta/cachedContents`)**:
   - Diff byte-exact payloads whenever `cachedTokens < 0.80 * prevInputTokens` within `< 5m` to pinpoint the exact divergent turn/tag (`firstDivergentTurnIdx`, `firstDivergentTag`) and auto-synthesize hoist/alias rules.
   - Learn user inter-turn pause distribution and pin Google's native `cachedContents` (`15m–30m` TTL) when pause gaps exceed 5m.
2. **Gemini Native Stream Auto-Cut (`gemini-stream-autocut.js`)**:
   - `autocut-toolpad` for Gemini: seal SSE cleanly the moment a syntactically complete `functionCall` batch finishes and redundant filler prose begins (zero `xhigh` downgrade).
   - `thought-loop` entropy detector: detect n-gram repetition collapse past `3,000` thought tokens to steer context hygiene on subsequent turns.
3. **Local Pre-Reasoning Signal Distiller & Wire Precog Bundling (`0` LLM tokens)**:
   - Strip noisy test/build logs (`> 4 KB`) locally via CHIMERA AST + traceback/assertion slicer (full log stored in lossless CAS) so Gemini converges in `~500` reasoning tokens instead of `4,500`.
   - Piggyback `<chimera_precog_bundle>` (`<= 1.2 KB` 2-hop AST definitions/callers from `SpeculativeCache`) directly inside `read_file` / traceback `functionResponse` payloads to collapse `3–4` sequential read turns into `1`.
4. **CHIMERA-DARWIN Pure (`UCB1` / Thompson Sampling, `0` LLM advisor)**:
   - Closed-loop parametric evolution directly optimizing measured `QE = (CompletedActions * CacheHitRate * QualityGate) / (DeltaGoogle5hPct + 0.01)` across bounded safe knobs (`cryogenicCeilingTokens`, `coldRebirthMinTokens`, `freshToolSieveChars`, `precogBundleMaxChars`, `tracebackSliceLines`, `explicitCacheTtlSec`), with `< 5 ms` automatic rollback and Win ⇄ `svhome` Champion Genome sync.

---

## 3. Part II — Paradigm Inversion: PROJECT PROMETHEUS-ZERO (Level 3: `15x–40x+` Compounding Self-Evolution)

Stop treating `Gemini 4 Neon xhigh` as a **Runtime CPU**. Invert the architecture so **Gemini is the Compiler / Neocortex** and **CHIMERA (`Win + svhome GPU + Colab 389 CU`) + TQuota are the Local Runtime OS + Sovereign Cerebellum**:

### Pillar A — Temporal Interceptor (`TQuota Local Reflex Cortex` — `0`-Token Synthetic Gemini SSE)
- Intercept Antigravity's tool-loop `POST` requests inside TQuota `:12500` BEFORE contacting Google.
- **Pre-Planned Execution Queue (Program Counter):** When Turn 1 emits a multi-step macro/plan, TQuota buffers steps `2..K` locally and streams synthetic, protocol-valid Gemini `functionCall` SSE frames back to Antigravity at **`0` Google tokens**, only waking Gemini on anomalies or real cognitive decisions.
- **Deterministic Symbolic Reflexes (`< 5 ms`):** Mechanical errors (`NameError` missing imports, PowerShell `&&`/CRLF quoting traps, file-not-found closest match, whitespace-drift patch mismatches) are fixed locally via CHIMERA AST + Immune Antibodies and streamed back to Antigravity without ever waking Gemini.

### Pillar B — One-Shot Quantum Superposition Tournament (`1` Gemini Call -> `K=3` Parallel Universes)
- On complex bugs/refactors, Gemini emits `K=2..3` ranked candidate patches + a verification predicate in **1 single turn** (`+300` tokens instead of `+3` full `40K`-in / `5K`-reasoning retry turns).
- CHIMERA `ShadowTournament` / `Ghost-Bubble` runs all `K` candidates in parallel across isolated worktrees (`Win + svhome` Iron Cage, `0` Google tokens), commits the exact passing branch atomically, and discards losing branches.

### Pillar C — Holographic Repo Twin (`Zero-Explore Turn 0`)
- Continuously maintain a topological AST + 10,000-bit Kanerva VSA + FTS5 Hologram of active repos across Win & `svhome`.
- **Reverse Attention Injection:** On Turn 0 (before the request leaves TQuota), query the Hologram (`< 15 ms`) using the user's prompt to inject the exact `<= 3 KB` minimal function slices + test contracts + invariants right into Turn 0 -> eliminating `5–8` exploratory `read_file`/`grep` turns altogether.

### Pillar D — Sovereign Self-Distilling Local Cerebellum (`Colab 389 CU` Training -> `svhome` GPU Inference, `0%` Codex / `0` Google Tokens)
- **Harvest:** Continuously collect scrubbed, test-verified `(repo_context, error/prompt) -> (tool_call / patch)` trajectories produced by `Gemini 4 Neon xhigh`.
- **Nocturnal Self-Distillation (`Colab 389 CU`):** Automatically LoRA fine-tune a compact sovereign `3B–7B` Local Cerebellum model on the operator's exact repos, tool schemas, and verified engineering patterns.
- **Live Cortico-Cerebellar Symbiosis (`svhome` GPU):** The Local Cerebellum handles routine tool continuations, semantic Cryogenic compression, and log diagnosis at **`0` Google quota**, escalating to `Gemini 4 Neon xhigh` (Neocortex) whenever calibrated confidence/entropy crosses threshold or on novel architectural/vision work.

### Pillar E — Thermodynamic Shared Prefix Spine (Cross-Thread KV-Cache Immortality)
- Canonicalize `systemInstruction + compacted tools + Hologram Repo Spine` into a single shared workspace prefix + Ski-Rental `v1beta/cachedContents` anchor so **every thread and subagent hits `90–98%` cache even on Turn 1 and after 20-minute pauses**.

### Pillar F — 3-Tier Gödelian Self-Evolution (`CHIMERA-GENESIS`)
- **Tier 1 (Minutes — Parametric):** UCB1 / Thompson Sampling tunes TQuota knobs against live `ΔGoogle 5h %`.
- **Tier 2 (Hours — Structural Code/Rule Synthesis):** Binary Cache-Diff Surgeon + Mnemosyne Immune Crystallizer synthesize & Iron-Cage-verify new regex/AST self-heal rules automatically.
- **Tier 3 (Days/Weeks — Neural Skill Migration):** Verified Neocortex (`Gemini 4 Neon`) mastery migrates into sovereign Cerebellum (`svhome` GPU via `Colab 389 CU`), driving Google quota consumption monotonically downward over time while total system intelligence climbs.

---

## 4. Phased Implementation Roadmap (Zero-Risk Incremental Shipping)

1. **Wave 1 (Immediate Hard ROI — Pure TQuota + CHIMERA):**
   - Root-cause fix for `warmPrefixHits = 0` + Binary Cache-Diff Forensics + Ski-Rental Explicit Cache (`v1beta/cachedContents`).
   - `gemini-stream-autocut.js` (`autocut-toolpad` + `thought-loop` detector) + Local AST/Traceback Pre-Distiller + Wire Precog Bundling.
2. **Wave 2 (Zero-Turn Local OS):**
   - `TQuota Local Reflex Cortex` (Deterministic AST/Antibody Reflex SSE + Local Plan Program Counter) — `0`-token fixes for mechanical tool errors & sequential steps.
   - `One-Shot Superposition Tournament` wiring into CHIMERA `ShadowTournament` + Holographic Turn-0 Reverse Attention Injection.
3. **Wave 3 (True Biological Self-Evolution):**
   - `CHIMERA-DARWIN PURE` closed-loop UCB1 optimizer on real `ΔshortPercent` with `< 5 ms` Auto-Rollback + Win ⇄ `svhome` Champion Genome sync.
   - Verified Trajectory Harvester -> Automated `Colab 389 CU` Cerebellum LoRA trainer -> `svhome` GPU Sovereign Cerebellum serving node.
