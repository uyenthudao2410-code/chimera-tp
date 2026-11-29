# CHIMERA-NCM Evolution — Next-Concept Modeling Across Organs 1–4

> **Research Anchor:** *Next-Concept Modeling* — Stanford Hazy Research (`arXiv:2610.14162`, MIT code: `HazyResearch/ncm`, checkpoints: `hazyresearch/ncm-checkpoints`, Apr 2026).
> **Doctrine Alignment:** Strictly obeys CHIMERA-ONE Laws 1–7 (`0 B` boot RSS, 100% Python stdlib, Zero-NumPy, Zero-Choke Law 2, `svhome` 15W Law 3 hard fuse, SHA-256 content-addressed Law 4, `auto_activated=False` Law 6).

## Architecture Map (7 Waves 1–3 Subsystems)

| Wave | ID | Subsystem | Module | Organ | Core Mechanism |
|---|---|---|---|---|---|
| 1A | `#1` | **CHIMERA-PYRAMID-CONTEXT** | `chimera_tp/platform/ncm/pyramid_context.py` | Organ 3 | 5-Level Lossless Concept Pyramid (`L0` 16B gist → `L4` raw SHA-256 slice) + `pyramid_survey` / `pyramid_zoom` |
| 1B | `#5` | **CHIMERA-CONCEPT-PRECOG** | `chimera_tp/platform/ncm/concept_precog.py` | Organ 3 | 3-Stage Coarse-to-Fine Speculative Prefetch (`Domain` → `Module` → `AST Symbol`) from first 10–30 stream tokens |
| 2A | `#4` | **CHIMERA-VSA-RVQ** | `chimera_tp/platform/ncm/vsa_rvq.py` | Organ 1/4 | 3-Level Residual Vector Quantization (`1,280 B` 10K-bit VSA → `6 B`, `213.3×`) + 3-Scale Friston Surprise (`coarse`/`mid`/`fine`) |
| 2B | `#2` | **CHIMERA-CONCEPT-WIRE** | `chimera_tp/platform/ncm/concept_wire.py` | Organ 1 | Progressive Hierarchical NCM × UEP-RLNC (`GF(256)`): `L0` Concept Header (`4×` FEC) + `L1` Summary (`2×` FEC) + `L2` Residual (`1×` FEC) |
| 3A | `#3` | **CHIMERA-MACRO-NCM SWARM** | `chimera_tp/platform/ncm/macro_swarm.py` | Organ 3 | 3-Phase Sudoku Refactor: Frozen Coarse Blueprint (`<= 400` tok) → Parallel Worker Expansion → AST/Runtime Residual Coherence Oracle (`auto_activated=False`) |
| 3B | `#6` | **CHIMERA-ADAPTIVE-NCM** | `chimera_tp/platform/ncm/adaptive_ncm.py` | Organ 4 | Solves Appendix I open limits via Friston Active-Inference **Adaptive Early-Exit** + **Surprise-Triggered Micro-Backtrack** + Galileo A/B Harness |
| 3C | `#7` | **CHIMERA-NCM-ARTILLERY** | `chimera_tp/platform/ncm/ncm_artillery.py` | Organ 2 | Out-of-process Nocturnal Concept Distiller (with lossless `akashic://sha256/...` Raw-RAG pointers), MBR/Oracle Speculative Drafter, CU-budgeted Colab T4 Bridge (Law 3 blocks `svhome`) |

## Lazy Endpoints & X-Ray Ops (`0 B` Boot RSS)

- **HTTP Substrate (`:9780`):**
  - `GET /v1/ncm/status`, `GET /v1/ncm/abi`, `GET /v1/ncm/pyramid`, `GET /v1/ncm/macro-swarm`, `GET /v1/ncm/adaptive`, `GET /v1/ncm/artillery`
  - `POST /v1/ncm/dispatch`, `/v1/ncm/pyramid`, `/v1/ncm/pyramid/zoom`, `/v1/ncm/precog`, `/v1/ncm/vsa-rvq`, `/v1/ncm/concept-wire`, `/v1/ncm/macro-swarm`, `/v1/ncm/adaptive`, `/v1/ncm/artillery`
- **Omega-Spine `chimera_xray_batch` ops:** `pyramid_survey`, `pyramid_zoom`, `ncm_precog`, `ncm_rvq`, `ncm_dispatch`
- **BIOS Cross-Organ Hooks:** `ActiveInferenceBrain.observe_multiscale_rvq_surprise(...)` and `SoulEngine.encode_rvq_6b(...)`
- **Zero-Lock-In Client:** `ChimeraClient.ncm_status()`, `ncm_abi()`, `ncm_dispatch()`
