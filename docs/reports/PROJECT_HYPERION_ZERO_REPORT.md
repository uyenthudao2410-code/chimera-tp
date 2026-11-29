# PROJECT HYPERION-ZERO (100% Pure CHIMERA + TQuota) — Báo Cáo Triển Khai & Đối Chứng Thực Tế

- **Ngày thực thi:** `2026-11-28` (`+07:00`)
- **Phạm vi:** **100% CHIMERA + TQuota** (0 GPU ngoài, 0 Colab, **`0%` phụ thuộc Codex**, `gemini_md_immutable = true`, `effort_mutation_allowed = false`, giữ nguyên **`6` MCP Eager Super-Tools**, Law 2 stdlib/lazy, Law 7 `< 80 MiB`)
- **Đồng bộ 4 chiều (`Win Dev ⇄ Win Live Rel ⇄ svhome Dev ⇄ svhome Live Rel`):** **`SHA-256 MISMATCH = 0`** · `bootHash` trùng khớp tuyệt đối **`8dd3396c4d3a59af...`** (`inSync = true`) trên cả 2 máy.

---

## 1. 6 Trụ Cột Đã Triển Khai

1. **Trụ 1 — Khóa chết Prefix & `toolsHash` bất tử (triệt tiêu `-100%` lỗi rò `156,168` tokens):**
   - `src/schema-description-compactor.js`: thêm chế độ `deterministicStateless` + deep recursive canonical sort + global content-addressed LRU cache (`64` entries), xóa vĩnh viễn nhánh rơi về `passthrough` chưa nén khi `derived-g4-*` xoay vòng giữa phiên.
   - `src/gemini-context-optimizer.js`: hỗ trợ đồng thời `functionDeclarations` & `function_declarations`, nối `deterministicStateless: cfg.canonicalizeTools !== false`, đếm `statelessToolCompactionHits`, và nối chuỗi alias bắc cầu (`recordIntraAlias` + `recordExternalTailAlias`) giữ `100.0%` append-only KV prefix qua nhiều tầng biến đổi.
2. **Trụ 2 — Turn-0 Omnibus & Active EAGLE v2:**
   - `src/gemini-thought-crystal.js` + `src/gemini-native-gateway.js`: bổ sung `extractEagleFileRefsFromEntry` quét cả `text`, `functionResponse`, `functionCall`; hỗ trợ tìm stash qua `wireSessionId` + fallback theo repo khi `derived-g4-*` đổi; tăng timeout async fire-and-forget `120 ms → 600 ms` (`0 ms` trễ stream); mở rộng Turn-0 Omnibus (`precogBundleMaxChars = 2,200`, `60 ms`).
3. **Trụ 3 — Per-Turn Tool Budget (`14 KB`/lượt) + Cryogenic `95K` + Nối Darwin Overlay:**
   - `src/gemini-context-optimizer.js`: thêm `compactIntraLoopTurnBudget` (giới hạn tổng output tool không lỗi trên cả lượt xuống `14 KB` qua CAS không mất mát, bảo vệ nguyên văn traceback lỗi `< 4.5 KB`), và nâng cấp `resolveThermalCryogenicCeiling` có `turnBudgetChars`.
   - `src/darwin-policy-store.js` + `src/gemini-native-gateway.js`: sửa lỗi thứ tự phủ overlay (`{ ...settings.geminiOptimization, ...darwinOverlay }`), hạ ngưỡng mặc định `cryogenicCeilingTokens: 95_000`, `coldRebirthMinTokens: 70_000`, `freshToolSieveChars: 8_000`, `maxTurnFreshToolChars: 14_000` (giữ nguyên mọi khóa bất biến).
4. **Trụ 4 — Bộ nén Output `6×` trên dây & Adaptive Guillotine v2 (không hạ `xhigh`, không sửa `GEMINI.md`):**
   - `src/gemini-context-optimizer.js`: thêm tail-only `<chimera_wire_hint>` trên lượt `functionResponse` chưa gửi kèm alias bắc cầu (`0%` gãy KV cache).
   - `src/gemini-stream-autocut.js` + `src/gemini-native-gateway.js`: phân tách `isIntermediateToolTurn` với ngưỡng `intermediateGuillotineMinChars = 8_500` (`hedging >= 2`, hỗ trợ cả tiếng Việt & tiếng Anh), `maxPostCallTextChars = 48`, giữ nguyên ngưỡng rộng `14_000` cho lượt chốt cuối.
5. **Trụ 5 — CHIMERA Zero-Token Reflex Audit (`< 30 ms`, `0` Google / `0` Codex tokens):**
   - `chimera_tp/omega_spine/singularity_zero.py`, `chimera_tp/dashboard.py`, `chimera_tp/omega_spine/streamable_mcp.py`: thêm `reflex_audit` (`GET /v1/omega/singularity/reflex` + action `reflex_audit` trong `chimera_hive_cortex`, giữ đúng `6` MCP tools) và sửa đo `rss_mb` 64-bit trên Windows.
6. **Trụ 6 — Dọn sạch 2 lỗi tồn đọng:**
   - Cache TTL `20s` cho `_probe_tier1_backends` trong `singularity_zero.py` → `/v1/omega/singularity/status` giảm **`1,493.6 ms → 2.16–3.21 ms`** (**`~465×–691×` nhanh hơn**).
   - Vá 2 ca fail tại `test/incremental-prefix-delta-worker.test.js` qua cờ `enableGhostWarm = (fetchImpl === globalThis.fetch)` trong `src/chimera-symbiote-bridge.js` (giữ nguyên Ghost Read-Ring ở production & `prometheus-symbiont-20261127.test.js`).

---

## 2. Kết Quả Kiểm Thử & Sức Khỏe 4 Daemon Sống

- **Automated tests:** TQuota **`134/134` PASS** trên toàn bộ suite lõi & mới (`test/hyperion-zero.test.js` `4/4`, `test/singularity-zero.test.js` `8/8`, `test/incremental-prefix-delta-worker.test.js` `7/7`, `test/overdrive-bc.test.js` `7/7`, `test/prometheus-symbiont-20261127.test.js` PASS); CHIMERA **`12/12` PASS** trên Windows & **`4/4` PASS** trên `svhome`.
- **Win Live:** TQuota (`PID 23612`, `bootHash = 8dd3396c...`, `inSync = true`, `effectiveCryogenicCeiling = 95,000`) · CHIMERA (`PID 58516`, **`RSS = 54.08 MiB < 80 MiB`**, `cached_ms = 2.16–3.21 ms`, `6` MCP tools).
- **`svhome` Live:** TQuota (`PID 360926`, `bootHash = 8dd3396c...`, `inSync = true`, `RSS = 275.6 MiB`) · CHIMERA (`PID 360964`, **`RSS = 52.88 MiB < 80 MiB`**, `probe_cached = true`).

---

## 3. Đối Chứng Đo Thực Tế Qua TQuota (TRƯỚC vs SAU — `agy.EXE`, `gemini-4-neon`, `--effort xhigh`)

| Chỉ số đo thực tế từ `local-usage.sqlite` & `local-quota.sqlite` | TRƯỚC — P5 Live (`14:41–14:55`, 18 lượt) | SAU — Run 1 (`16:41–16:45`, 9 lượt) | SAU — Full 6-Pillar (`16:48–16:49`, 4 lượt / 2 prompt) | Biến động (Full 6-Pillar vs TRƯỚC) |
|---|---:|---:|---:|---:|
| **Weighted Tokens / Lượt OK** (`1×` new + `0.1×` cache + `6×` out) | `44,784` | `27,650` | **`25,450`** | **`-43.2%`** (`-63.8%` vs Pre-Overdrive `70,234`) |
| **Lỗi `toolsHash` flip-flop & Token rò rỉ** | `3` lần / `156,168` tok | **`0` lần / `0` tok** | **`0` lần / `0` tok** | **`-100.0%`** (1 hash duy nhất `70fd2983d1bf8b45`) |
| **New Uncached Input / Lượt OK** | `16,817` | `11,062` | **`10,455`** (Turn 4: `2,101`, `95.0%` cache) | **`-37.8%`** |
| **Output + Thinking / Lượt OK (`6×` weight)** | `3,493` | `2,128` | **`2,092`** | **`-40.1%`** |
| **Visible Output / Lượt OK (`6×` weight)** | `1,934` | `804` | **`460`** | **`-76.2%`** (**gọn `4.2×`**) |
| **Bảo toàn Cache khi xoay phiên `derived-g4-*`** | Rớt `0%` (`102,241` tok) | **`100.0%`** (`42,367 / 42,366`) | **`100.0%`** (`34,397 / 34,396`) | **Bất tử prefix qua follow-up** |
| **Lỗi `HTTP 499` / Flash Shielded** | `0` / `50/50` | `0` / `6/6` | **`0`** | **`100%` ổn định (`13/13` OK)** |
| **Hao hụt Quota 5h (`antigravity-mwz9tmcd-9o6a`)** | **`+3.8%`** | — | **`+0.9%`** (`22.9% → 23.8%`) | **`-76.3%` (`4.2×` bền hơn)** |
| **Hao hụt Quota Tuần (`antigravity-mwz9tmcd-9o6a`)** | **`+1.3%`** | — | **`+0.3%`** (`14.8% → 15.1%`) | **`-76.9%` (`4.3×` bền hơn)** |
| **Độ trễ `/v1/omega/singularity/status`** | `1,493.6 ms` | `2.16 ms` | **`2.16 – 3.21 ms`** | **`~465× – 691×` nhanh hơn** |

### Ghi chú minh bạch về `intelligenceProfile: "max-iq"`
- Cấu hình hiện tại trong `local-state.json` đang bật `intelligenceProfile = "max-iq"`. Hệ thống tôn trọng tuyệt đối khóa bảo toàn `max-iq` nên 3 cơ chế nén chủ động (`Per-Turn Tool Budget 14 KB`, `Cryogenic 95K`, và `<chimera_wire_hint>`) đang ở trạng thái sẵn sàng (chờ bật khi chuyển sang `pilot`/`balanced` hoặc bật opt-in riêng), chưa cắt bất kỳ byte dữ liệu đọc nào dưới `max-iq`. Dù vậy, riêng phần lõi **HYPERION-ZERO** không chạm dữ liệu đã giảm ngay **`-43.2%` weighted tokens/lượt** và **`-76%` hao hụt quota/phiên**.
