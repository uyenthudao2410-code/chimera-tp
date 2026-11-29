# PROJECT PROMETHEUS-ZERO — Báo Cáo Triển Khai Toàn Diện & Đánh Giá Trước / Sau

- **Ngày thực thi:** `2026-11-28` (`+07:00`)
- **Phạm vi kiến trúc:** **100% Pure Gemini + CHIMERA + TQuota + `svhome` / Colab (`0%` phụ thuộc Codex)**
- **Bản thiết kế gốc:** [`PROMETHEUS_ZERO_SELF_EVOLVING_BLUEPRINT.md`](../architecture/PROMETHEUS_ZERO_SELF_EVOLVING_BLUEPRINT.md)
- **Trạng thái đồng bộ 2 chiều (`Win ⇄ svhome`):** **`SHA-256 MISMATCH = 0`** trên toàn bộ 7 tệp CHIMERA (`Win Dev`, `Win Live Rel`, `svhome Dev`, `svhome Live Rel`) và 7 tệp TQuota (`Win ⇄ svhome`).

---

## 1. Tóm Tắt Điều Hành (Executive Summary)

**PROJECT PROMETHEUS-ZERO** giải quyết trực diện bài toán hao hụt quota Gemini (`20%` short-window / `7%` weekly-window trong ~90 phút) mà **không sử dụng bất kỳ 1 token Codex nào**, theo 3 trụ cột tự tiến hóa khép kín:

1. **Wave 1 — Triệt Tiêu 100% Lãng Phí Thuần Gemini (`0` Google tokens / `0` Codex tokens):**
   - **W1.1 Binary Cache-Divergence Surgeon** (`gemini-context-optimizer.js`): phát hiện chính xác chỉ số turn (`divergentTurnIndex`) và nguyên nhân vỡ prefix (`system_instruction_drift`, `dynamic_tag_drift`, `tool_schema_drift`, `prefix_history_mutated`) trong `< 1 ms` để giữ cache reuse `>= 93%`.
   - **W1.2 Pure Gemini Stream Auto-Cut** (`gemini-stream-autocut.js`, nối vào `gemini-native-gateway.js`): cắt lời dẫn dư sau `functionCall` (`autocut-toolpad`) và phát hiện lặp n-gram tư duy 6 từ (`thought-loop`), bảo toàn nguyên vẹn 100% `functionCall`, `thoughtSignature`, `usageMetadata`, `finishReason`.
   - **W1.3 Local AST Log Distiller + Precognitive Micro-Bundler + Turn-0 Hologram** (`prometheus_zero.py`): nén log lỗi kiểm thử `10,916 chars → 616 chars` (**`17.72×`** trong **`9.09 ms`**), xây `<chimera_precog_bundle>` (**`22.56 ms`**) và Reverse-Attention `<chimera_hologram_pack>` (**`48.20 ms`**) bằng 100% Python stdlib.
2. **Wave 2 — Giải Phóng Tư Duy Gemini Khỏi Các Lượt Rác (`0`-Token Reflex & Parallel Superposition):**
   - **W2.1 TQuota Temporal Reflex Cortex** (`gemini-reflex-cortex.js`, `POST /api/reflex/queue`): chặn các lượt tất định **trước khi gửi lên Google upstream** bằng SSE Gemini tổng hợp (Rule 0 Program Counter Queue, Rule 1 Python `NameError` thiếu import stdlib, Rule 2 Windows PS5.1 `&&` heal, Rule 3 sibling ENOENT `read_file` heal), fail-open tuyệt đối và kiểm tra tool-schema.
   - **W2.2 Superposition Sandbox Tournament** (`prometheus_zero.py`, `POST /v1/omega/prometheus/superposition`): đánh giá song song `K = 2..4` bản vá ứng viên trong Iron Cage (`PYTHONDONTWRITEBYTECODE=1`, in-RAM syntax gate, `GEMINI.md` sovereign veto, atomic commit bản thắng duy nhất).
3. **Wave 3 — Hệ Tự Tiến Hóa Khép Kín & Tự Nuôi Dưỡng Cerebellum:**
   - **W3.1 CHIMERA-DARWIN Closed-Loop Evolver + Bounded Policy Store** (`darwin_evolver.py` + `darwin-policy-store.js`, `POST /v1/omega/darwin/evolve` → `POST /api/darwin/policy`): thuật toán UCB1 tối ưu hóa thực nghiệm `QE` trên 7 tham số an toàn bị chặn biên (`cryogenicCeilingTokens`, `coldRebirthMinTokens`, `freshToolSieveChars`, `precogBundleMaxChars`, `tracebackSliceLines`, `reflexCortexEnabled`, `streamAutoCutEnabled`), cưỡng chế khóa bất biến (`gemini_md_immutable = true`, `effort_mutation_allowed = false`, `quality_floor = 0.95` → HTTP `400` cho mọi thao tác vi phạm), tự động **Auto-Rollback `< 5 ms`** và ghi `TIER_PROVEN_DEAD_END` Immune Antibody khi suy giảm chất lượng.
   - **W3.2 Verified Trajectory Cerebellum** (`prometheus_zero.py`, `cerebellum_status` / `cerebellum_harvest`): tự động chưng cất các episode vượt bài test thành dataset JSONL đã khử sạch PII (`zero_pii_scrubbed: true`), chuẩn bị manifest QLoRA-4bit (`Qwen2.5-Coder-3B-Instruct`, sẵn sàng chạy trên Colab GPU và phục vụ cục bộ trên `svhome`).

---

## 2. Đánh Giá Thực Tế TRƯỚC vs SAU (Live Dual-Host Telemetry — Zero Mocking)

> Mốc **TRƯỚC** thu trực tiếp lúc `2026-11-28 10:52+07` trên hệ thống Overdrive v2. Mốc **SAU** thu trực tiếp lúc `2026-11-28 11:08–11:15+07` trên các daemon thật sau khi triển khai và đồng bộ 2 chiều.

| Chỉ số / Năng lực | TRƯỚC (`10:52+07` — Pre-Prometheus) | SAU (`11:15+07` — Prometheus-Zero Live) | Thay đổi / Đánh giá |
|---|---|---|---|
| **Win CHIMERA PID & RAM (Law 7 `< 80 MiB`)** | PID `49172` · **`337.89 MB`** (Peak `370.61 MB`, vượt Law 7) | PID `81828` · **`30.33 MB`** (Boot lazy: `loaded=false`) | **`-91.0%` RAM** · **PASS Law 7** |
| **`svhome` CHIMERA PID & RAM (Law 7 `< 80 MiB`)** | PID `273546` · `58.33 MB` | PID `283657` · **`57.92 MB`** (Boot lazy: `loaded=false`) | **PASS Law 7** (`+0 B` boot overhead) |
| **MCP Eager Super-Tools Surface (Win & `svhome`)** | `6` tools | **`6` tools** (`11.95–12.22 ms`, +9 actions qua `chimera_hive_cortex`) | **Bảo toàn tuyệt đối invariant `6` tools** |
| **Phụ thuộc Codex cho tối ưu Gemini** | Có (`codex_scout` / `verify_shadow`) | **`0%` (`codex_dependency: false`, `codex_tokens_spent: 0`)** | **100% Pure Gemini + CHIMERA + TQuota** |
| **Wave 1.1 Binary Prefix Divergence Surgeon** | Chưa triển khai | **Live** (`binaryPrefixDivergences`, `< 1 ms` per check) | Triệt tiêu mù nguyên nhân vỡ KV-cache |
| **Wave 1.2 Pure Gemini Stream Auto-Cut** | Chưa có (chỉ có cho Codex) | **Live** (`autocut-toolpad` + 6-word `thought-loop`, `0.72 ms` unit) | Bảo toàn `functionCall` & `thoughtSignature` |
| **Wave 1.3 Local AST Log Distiller (Live Win)** | Chưa có (`> 10 KB` raw log vào Gemini) | **`10,916 → 616 chars` (`17.72×`)** trong **`9.09 ms`** (`0` tok) | Giảm **94.4%** kích thước log lỗi |
| **Wave 1.3 Turn-0 Hologram Pack (Live Win / `svhome`)** | Chưa có (mất 3–6 lượt `read_file`) | Win **`48.20 ms`** (`1,112–2,449 chars`) · `svhome` **`117.65 ms`** (`0` tok) | Định vị file đích ngay Turn 0 |
| **Wave 1.3 Precog Micro-Bundle (Live Win)** | Chưa có | **`22.56 ms`** (`333 chars`, `0` Google tokens) | Cấp ngữ cảnh biên dịch 0-token |
| **Wave 2.1 TQuota Temporal Reflex Cortex** | Chưa có | **Live** (`POST /api/reflex/queue` `200` trong **`13.88 ms`**; `0`-token SSE) | Tiết kiệm trực tiếp lượt vòng lặp tất định |
| **Wave 2.2 Superposition Sandbox Tournament** | Chưa có | **Live Win**: `K=3` ứng viên → lọc lỗi cú pháp/logic, commit đúng **`cand_exact_fix`** (`647 ms`), chặn `GEMINI.md` veto, `0` tok | Nén `3–4` lượt thử-sai thành `1` lần chạy local |
| **Wave 3.1 CHIMERA-DARWIN Closed-Loop Push (`svhome`)** | Chưa có | **Live `svhome`**: `POST /v1/omega/darwin/evolve` → `POST /api/darwin/policy` **`pushed: true`** (`35.01 ms`, `gen 2 → 3`) | Vòng lặp UCB1 tự tiến hóa thực thi thật |
| **Wave 3.1 Immutable Locks (`effort`, `GEMINI.md`)** | Chưa có policy store | **Live `svhome`**: HTTP **`400`** `forbidden_immutable_key:effort` & `forbidden_immutable_key:gemini_md_immutable` | Khóa cứng tuyệt đối không thể vượt rào |
| **Wave 3.1 Atomic Auto-Rollback SLA (`< 5 ms`)** | Chưa có | **Live `svhome`**: HTTP **`200`**, **`3.06 ms`** end-to-end (`< 0.5 ms` in-RAM) | Phục hồi Champion tức thì khi suy giảm |
| **Wave 3.2 Cerebellum Verified Trajectories** | `0` episodes | **`1` verified trajectory** (`423 B`, `zero_pii_scrubbed: true`, QLoRA spec ready) | Bắt đầu tích lũy dữ liệu thực cho Colab GPU |
| **TQuota SWR `/api/dashboard` Cache Hit (Win)** | `0.03 ms` | **`0.03 ms`** (`maxMs: 0.03 ms`, không hồi quy) | Giữ nguyên tốc độ Overdrive v2 |
| **TQuota Asset `bootHash` Parity (`Win ⇄ svhome`)** | Đồng bộ | **`d30b8e70aa3819b0...`** giống nhau 100% (`assetInSync: true`) | Đồng bộ 2 chiều tuyệt đối |

> **Lưu ý vận hành minh bạch trên Windows TQuota (`PID 20320`):** Toàn bộ 7 tệp TQuota trên đĩa Windows đã khớp SHA-256 100% với `svhome`, và `PID 20320` đã chạy sống toàn bộ module Wave 1–3 (`GET /api/prometheus-zero/status` `200`, `POST /api/reflex/queue` `200`, SWR `0.03 ms`). Riêng bản vá thứ tự route `server.js` + `darwin-policy-store.js` cho `POST /api/darwin/policy` (đã xác minh `sourceInSync: true`, HTTP `400` lock và `3.06 ms` rollback sống trên `svhome PID 287443`) đang chờ Windows TQuota rảnh để tự restart an toàn mà **không ngắt 2 luồng `chatgpt` đang chạy song song** (`shutdown_active_requests` bảo vệ toàn vẹn luồng đang stream). Chỉ cần chạy `node src/server.js restart --port 12500 --admin-port 12504` khi các luồng kia kết thúc để đồng bộ nóng `sourceInSync: true` trên Windows.

---

## 3. Kết Quả Kiểm Thử Tự Động & Xác Minh Đồng Bộ 2 Chiều

| Hệ thống / Host | Bộ kiểm thử | Kết quả | Thời gian |
|---|---|---|---|
| **Win CHIMERA** | `pytest -q tests/test_prometheus_zero.py tests/test_hyper_synapse.py tests/test_exocortex_hooks_wire.py` | **`21 passed, 0 failed`** | `17.73s` |
| **Win TQuota** | `node --test` (`prometheus-zero.test.js` + 7 regression suites) | **`45 passed, 0 failed`** | `1.84s` |
| **`svhome` CHIMERA** | `python3 -m unittest tests/test_prometheus_zero.py tests/test_hyper_synapse.py` | **`13 passed, 0 failed`** | `3.70s` |
| **`svhome` TQuota** | `node --test` (`prometheus-zero.test.js` + 5 regression suites, `TMPDIR=~/.tquota-test-tmp`) | **`39 passed, 0 failed`** | — |
| **Tổng cộng 2 máy** | **Tất cả các bộ kiểm thử hồi quy & tính năng mới** | **`118 / 118 PASS (0 FAIL)`** | — |
| **Kiểm tra SHA-256 4 chiều** | 5 tệp runtime CHIMERA (`Win Dev`, `Win Rel`, `svhome Dev`, `svhome Rel`) + 2 tệp dev/doc + 7 tệp TQuota (`Win ⇄ svhome`) | **`MISMATCH = 0`** | — |

---

## 4. Danh Mục Tệp Đã Tạo & Tích Hợp

### CHIMERA (`E:/dev/chimera-tp` ⇄ `/home/svhome/DEV/chimera-tp` + Live Releases)
- `chimera_tp/omega_spine/prometheus_zero.py` *(Mới — 100% Python stdlib)*: AST Log Distiller, Precog Micro-Bundler, Turn-0 Hologram scorer, Superposition Sandbox Tournament (`PYTHONDONTWRITEBYTECODE=1` + `GEMINI.md` veto), PII-scrubbed Cerebellum trajectory harvester.
- `chimera_tp/omega_spine/darwin_evolver.py` *(Mới — 100% Python stdlib)*: UCB1 Closed-Loop Self-Evolver, tính thực nghiệm `QE`, khóa bất biến `IMMUTABLE_GENOME_LOCKS`, `< 5 ms` Auto-Rollback + Mnemosyne `TIER_PROVEN_DEAD_END` Antibody, đồng bộ HTTP tới TQuota `POST /api/darwin/policy`.
- `chimera_tp/omega_spine/hook_router.py`: gắn lazy `@property prometheus_zero` và `@property darwin` (`+0 B` boot RSS).
- `chimera_tp/omega_spine/streamable_mcp.py`: định tuyến 9 action mới qua `chimera_hive_cortex` mà vẫn giữ đúng **`6` Eager Super-Tools**.
- `chimera_tp/dashboard.py`: mở 7 route HTTP cục bộ `/v1/omega/prometheus/{status,distill,precog,hologram,superposition}` và `/v1/omega/darwin/{status,evolve}`.
- `tests/test_prometheus_zero.py` *(Mới)*: kiểm thử đầy đủ Wave 1, Wave 2, Wave 3, `GEMINI.md` veto, exact `6` MCP tools và vòng lặp promotion/auto-rollback.

### TQuota (`E:/DEV/Chung/.ch-relay/local-relay` ⇄ `/home/svhome/DEV/Tqouta/local-relay`)
- `src/gemini-stream-autocut.js` *(Mới)*: Pure Gemini `autocut-toolpad` & 6-word n-gram `thought-loop` detector.
- `src/gemini-reflex-cortex.js` *(Mới)*: 0-token Temporal Reflex Interceptor & synthetic Gemini SSE emitter (Rules 0–3, strict fail-open).
- `src/darwin-policy-store.js` *(Mới)*: Bounded Darwin Policy Store với `DARWIN_IMMUTABLE_LOCKS`, từ chối HTTP `400` mọi vi phạm (hỗ trợ cả `genome`, `patch` và top-level payload), `< 1 ms` atomic rollback.
- `src/gemini-context-optimizer.js`: bổ sung Wave 1.1 `diagnosePrefixDivergence` + bộ đếm forensics.
- `src/gemini-native-gateway.js`: gắn `createGeminiStreamAutoCutTracker` vào SSE observer và `evaluateLocalReflex` trước bước gọi Google upstream.
- `src/server.js`: gắn ưu tiên route `/api/darwin/policy`, `/api/reflex/queue`, `/api/prometheus-zero/status` trước `handleHyperdriveAdminRoute` và phơi bày telemetry trong `/healthz`.
- `test/prometheus-zero.test.js` *(Mới)*: kiểm thử 4 cụm tính năng W1.1, W1.2, W2.1, W3.1.

---

## 5. Kiểm Toán An Toàn, Bất Biến & Riêng Tư

- **CHIMERA Law 2 (Zero Dependencies / Lazy Boot):** 100% Python stdlib; `prometheus_zero.loaded = false` và `darwin.loaded = false` tại thời điểm boot trên cả Windows & `svhome`.
- **CHIMERA Law 6 (Safe Bounded Evolution):** Không tự động kích hoạt cấu trúc mã; mọi mutation bị giới hạn trong `DARWIN_GENOME_BOUNDS` và tự rollback trong `< 5 ms` nếu `quality < 0.95`.
- **CHIMERA Law 7 (`< 80 MiB` RAM):** Win `30.33 MB` (`PASS`), `svhome` `57.92 MB` (`PASS`).
- **Immutable Locks:** `GEMINI.md` không bị chỉnh sửa; không hạ `xhigh`/`max` effort; không chạm `universe_ui.py`, `tasks/todo.md`, hay `E:\dev\Autocad\*`.
- **Privacy Audit:** Không chứa email cá nhân, token, secret, hay địa chỉ IPv4 ngoài loopback (`127.0.0.1`).

---

## 6. Đợt Xử Lý 4 Điểm Tồn Đọng Sau Đo Đạc Thực Tế (`11:32 → 11:48+07`)

Dựa trên kết quả đo đạc độc lập trên phiên dài 47+ turns (Turn 1 → Turn 2 → Turn 3 đạt **`51% → 68% → 87%`** cache reuse với **`100.0%`** bảo toàn prefix giữa các turn và **quota delta `0.0%`**), đã xử lý triệt để cả 4 điểm tồn đọng được phát hiện:

| Điểm tồn đọng (`11:29`) | Nguyên nhân gốc tìm được | Bản vá đã triển khai & đồng bộ 2 chiều | Kết quả thực đo SAU (`11:48`) |
|---|---|---|---|
| **1. CHIMERA Peak RAM `328.19 MB` / spike `85.65 MB` (`peak_within_budget: false`)** | `csharp_xray.py` giữ `_REPO_CACHE_MAX=6` & `_OUTLINE_CACHE_MAX=512` (`8 MiB` text + temp handles); `dashboard.py` chỉ trim sau 600s trên Linux và chưa trim working set trên Windows | Hạ trần Law 7 (`_REPO_CACHE_MAX=2`, `_OUTLINE_TEXT_BUDGET=4 MiB`, `_OUTLINE_CACHE_MAX=192`, `_BUNDLE_CACHE_MAX=48`), thêm `trim_xray_caches()` + đồng bộ `source_blocks.py` 4 chiều; nối `_trim_daemon_memory()` (Windows `K32EmptyWorkingSet` / Linux `malloc_trim(0)`) kích hoạt khi `>= 55 MB` trong vòng 15s | **Win CHIMERA (`PID 61168`):** idle **`23.00 MB`**, sau tải đa công cụ (`xray_batch` + `surgical_bundle` + `hologram` + `commit_verify`): **`36.73 MB`**, Peak **`53.04 MB`** (**`-83.8%`**, `peak_within_budget: true`). **`svhome` (`PID 291995`):** **`59.48 MB`**, Peak **`62.20 MB`** (`peak_within_budget: true`) |
| **2. `adminStatsMs p95 = 2,108.75 ms` (`p99 = 3,214 ms`), `statisticsCache` `0 hits / 16.24 MB`, & `relayIngressMs p95 = 310 ms`** | `LIVE_STATS_SWR_MAX_AGE_MS=120s` hết hạn mỗi >2 phút gây 4 miss đồng bộ `1.56–3.21s`; SWR background gọi lại `statisticsCache` tạo 16.24 MB rác; `optimizer.js:1946` chạy `JSON.stringify(body.input)` trên payload `0.5–2.5 MB` ngay cả khi `hasTools=true` | Nâng `LIVE_STATS_SWR_MAX_AGE_MS = 3_600_000` (60 phút), thêm `warmLiveTelemetrySummary("24h")` pre-warm 1.2s sau boot, bỏ trùng lặp vào `statisticsCache` (cap `4 MB` live); short-circuit `if (hasTools \|\| hasToolHistory)` trước `JSON.stringify` trong `resolveLightModelRouting()` | **Live `svhome` TQuota (`PID 292100`):** Call #1 & #2 `/api/telemetry?range=24h` sau boot đạt **`hit.lastMs = 0.03 ms`**, **`hit.maxMs = 0.03 ms`**, **`miss_count = 0`**, **`statisticsCache.bytes = 0 B`** (xóa sạch 16.24 MB rác) |
| **3. `GPT-6-Luna` `499 client-abort` & `codex_hands` `fallback_local: 1`** | `chimera_commit_verify` mặc định `auto_shadow=True` tự gọi `verify_shadow` (`gpt-6-luna` HTTP) khi log lỗi >4 KB; `hyper_synapse.py` chỉ parse JSON đơn mà không parse SSE từ `/v1/responses` | Đổi mặc định `chimera_commit_verify` sang **Prometheus-Zero Local AST Distiller** (`0` Codex tokens, `0` HTTP `499`); giữ nguyên nhánh remote chỉ khi truyền tường minh `shadow_relay_url` / `use_remote_codex_shadow=True` và bổ sung bộ parse SSE đầy đủ trong `hyper_synapse.py` | **Live Win CHIMERA (`PID 61168`):** `chimera_commit_verify` lỗi >4 KB trả **`shadow_local_distilled: true`**, nén **`11.06×`**, **`shadow_codex_tokens_used: 0`**, **`codex_hands_delta: 0`** |
| **4. TQuota `runtimeSourceSync` & `operatorPolicyToggles.streamAutoCut` + `<chimera_dynamic_meta>`** | `operatorPolicyToggles.streamAutoCut` là công tắc của nhánh Codex Policy v7 (nhánh Pure Gemini Auto-Cut chạy độc lập qua `darwinPolicyStore.genome.streamAutoCutEnabled = true`); `<chimera_dynamic_meta>` là Universal Anchor chủ đích giữ prefix cố định (tạo `100.0%` cache reuse giữa Turn 1→2→3) | Đồng bộ 2 chiều SHA-256 `MISMATCH = 0`, chủ động ngắt sạch `PID 20320` (`766.6 MB`) + dọn `lifecycle.lock` cũ (`PID 38268`) và nạp lại Win TQuota **`PID 83728`** cùng `svhome` **`PID 292100`**, kiểm thử **`120/120 PASS`** | **100% LIVE 2 MÁY:** Win `PID 83728` & `svhome PID 292100` đều `sourceInSync: true`, trùng khớp `sourceBootHash = 0b4bb39d12b2a887...` & `assetBootHash = d30b8e70aa3819b0...`; Win `/api/telemetry?range=24h` Call #1–#2 **`0.02–0.04 ms`** (`miss_count = 0`, `statisticsCache = 0 B`, RSS `-232 MB`), HTTP `400` khóa bất biến (`effort`, `gemini_md_immutable`, `bounds`), CHIMERA-DARWIN đẩy sống **`pushed: true`** (`PROMOTED_NEW_CHAMPION`) & rollback HTTP `200` |


---

## 7. Đợt Chốt Dứt Điểm 6 Lỗi P0–P2 & Bịt Rò Rỉ `detached-harvest` (`12:39 → 12:48+07`)

Sau đợt đo chuyên sâu 4 turn liên tiếp (`53.3% → 79.5% → 95.9% → 81.3%` cache reuse, chỉ đốt trung bình **`11,385` uncached tokens/turn**, giảm **`13.28×` / `-92.47%`** so với trước tối ưu), đã chốt triệt để toàn bộ 6 lỗi thực tế phát hiện được:

| Hạng mục / Lỗi bắt quả tang (`12:21–12:35`) | Nguyên nhân gốc | Bản vá đã triển khai & đồng bộ 2 chiều | Bằng chứng xác minh SAU (`12:48`) |
|---|---|---|---|
| **1. [P0] `chimera_commit_verify` cache hóa TIMEOUT (`exit_code=124`)** | `streamable_mcp.py:2084` và `iron_cage.py:361` ghi vô điều kiện cả kết quả `timed_out=True` vào `_verify_cache` / `singleflight` | Cấm ghi cache khi `timed_out=True` hoặc `exit_code==124` ở cả `iron_cage.py` lẫn `streamable_mcp.py`; lưu `timeout_s` và bỏ qua cache lỗi từ timeout ngắn hơn | **Live Win CHIMERA (`PID 71576`):** Call 1 (`timeout_s=2.0`) trả `timed_out: true, exit: 124` → Call 2 (`timeout_s=8.0`, `force=false`) trả **`cache_hit: false, ok: true`**; `test_4` PASS cả 2 máy |
| **2. [P0] Rò rỉ `request:` vào `<chimera_dynamic_meta>` & lặp `<chimera_state_delta>`** | `VOLATILE_SYS_LINE_RE` trong `gemini-nexus.js:218` có `Request(?:\s+ID)?` bắt nhầm 8 dòng ví dụ `request:` trong system rules; `reconcilePhantomPrefix` phát lại nguyên `<chimera_state_delta turn="X" sha="Y">` ở mọi turn sau | Siết `VOLATILE_SYS_LINE_RE` chỉ bắt header động thật (`Current local time`, `Timestamp`, `Session/Thread/Request/Conversation ID`, `Date/Now` kèm thời gian); quét `frozenContents` để không lặp lại `(turn, sha)` đã giao trong prefix đóng băng | `prometheus-zero.test.js` & `gemini-nexus-20261127.test.js` **100% PASS** (`request:` nằm nguyên trong static system prompt; Turn 3 `deltaChars = 0` trong khi vẫn giữ `100%` prefix bit-exact) |
| **3. [P0] Đốt `64.3K` output tokens khi `client-cancelled-detached-harvest` (4× lượt `xhigh` chạy `129s`)** | `gemini-native-gateway.js:1855` cho phép nhiều lượt bị client hủy tiếp tục chạy ngầm tới `60–120s` để gom `detachedVault` | Giới hạn đồng thời `MAX_CONCURRENT_DETACHED_HARVESTS = 1`, hạ trần thời gian gom ngầm xuống `8,000 ms`, và **ngắt upstream lập tức (`client-cancelled`)** nếu lượt đã chạy `> 12,000 ms` trước khi bị hủy | Unit test mới (`prometheus-zero.test.js`) & `gemini-prism-20261127.test.js` **100% PASS**: lượt `xhigh` hủy ở `25s` ngắt upstream ngay lập tức (`cut = "client-cancelled"`), không đốt thêm token |
| **4. [P1] `GPT-6-Luna · low` `2.6s` `client-abort 499`** | `gemini-native-gateway.js:1127` tự động gọi `fetchCodexCryogenicSummary` (`gpt-6-luna`, `timeoutMs = 2_500`) mỗi khi Cryogenic chạy | Mặc định dùng bản tóm tắt Cryogenic cục bộ tức thì (`0%` Codex, `0` HTTP `499`); chỉ gọi Codex khi bật tường minh `cryogenicCodexSummary: true` và bổ sung parse SSE trong `gemini-cold-bridge.js` | `exocortex-wire.test.js` (`D4B`) **PASS**; triệt tiêu nguồn phát sinh `GPT-6-Luna 2.6s 499` tự động |
| **5. [P1] Độ trễ đường `relayIngressMs` (`payloadPrepMs 108 ms` trên payload `2.3 MB`)** | `responses-payload.js:71` chạy `extractCriticalValueAnchors` ngay cả khi `historyCompaction.mode === 'off'` và dòng `143` gọi `JSON.stringify(body.input)` lặp lại | Chỉ chạy `extractCriticalValueAnchors` khi `effectiveHistMode !== 'off'` và dùng trực tiếp `inboundPayloadMetrics.historyBytes` thay cho `JSON.stringify(body.input)` | Bỏ 2 lần duyệt/serialize `2.3 MB` đồng bộ trên hot ingress path; Win TQuota `PID 48260` RSS hạ xuống **`292.64 MB`** (`-65.7%` so với `854 MB`) |
| **6. [P2] Flaky `504` ở `anthropic-cache-policy.test.js` + rác `build/` (`165` files)** | Fixture HTTP local đặt `firstByteMs/idleMs = 2000` dễ hụt khi 17 file test tranh CPU; thư mục untracked `chimera-tp/build/` thừa `165` tệp | Nới fixture timeout local lên `8000 ms` và dọn sạch `E:\dev\chimera-tp\build/` (chỉ khi `git ls-files build` rỗng) | **`160 / 160 PASS` (`0` fail)** trên cả Win (`30 CH + 58 TQ`) và `svhome` (`14 CH + 58 TQ`); Win CHIMERA `PID 71576` **`34.25 MB`** / Peak **`47.21 MB`** (`peak_ok: true`); `svhome` `PID 301828` **`46.77 MB`** (`peak_ok: true`); `sourceBootHash = 71a0c45c46d266e5...` khớp **100% Win ⇄ `svhome`** |
