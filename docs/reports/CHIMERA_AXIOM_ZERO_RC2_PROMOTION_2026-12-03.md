# Nghiệm thu AXIOM-ZERO RC2 và Lộ trình Đưa lên Chính thức (Official Go-Live Blueprint)

**Ngày chốt:** `03/12/2026` · **Phiên bản:** `CHIMERA-TP 18.0.0` (`AXIOM-ZERO-RC2`) · **Nhánh:** `codex/workstation-integration-20261127` · **HEAD gốc:** `3aaae2a2ce8bc83838ca8757c1e80df7e964d7b3`.

**Tài liệu nền & biên nhận RC2:** [Học thuyết Hợp nhất CHIMERA-ONE](../UNIFICATION_DOCTRINE.md) · [Báo cáo RC1 tiền nhiệm](CHIMERA_AXIOM_ZERO_RC1_PROMOTION_2026-12-03.md) · [Manifest bàn giao RC2](../../tasks/axiom_zero_rc2_delivery_20261203.json) · [Khảo sát vận hành thực địa](../../tasks/axiom_zero_rc1_ops_probe_20261203.json).

---

## Quyết định điều hành (GO / NO-GO)

| Cấp độ triển khai | Trạng thái | Căn cứ định lượng trực tiếp trên RC2 |
|---|---|---|
| **1. Nghiệm thu phần mềm, tự động hóa rollout & triển khai `Shadow` trên 2 nút (`win-desktop` + `svhome`)** | **ĐẠT (GO — 0 điểm chặn phần mềm/rollout còn mở)** | Toàn bộ **3 lỗ hổng rollout thực địa** phát hiện ở RC1 đã được đóng kín trong mã nguồn (`ReleaseConductor.stage_from_wheel()`, `chimera_release_watcher.py` tự gỡ xung đột drop-in `zzzzzzzzzz-*` + tự ghi `98-compact-index.conf` + `compileall` + Windows `PT0S`, `prepare_rc_commits.py` phân lô 5 commit sạch tự động). **2/2 wheel RC2** khớp **`263/263`** tệp từng byte với checkout + đủ **9/9** nhóm ký hiệu RC2/RC1 trong kho ZIP; hồi quy Windows **28 tệp** đạt **`224 passed, 4 skipped, 186 subtests passed`** (`414` mục JUnit, exit `0`, **không cần đặt tay `NO_PROXY`**); Linux WSL2 đạt **`28/28 passed`** (`9/9` PeerGuard + `10/10` Rollout Hardening + `9/9` Frontier RC2 Polish, exit `0`); bridge ORAM Windows↔WSL2 **`1/1`** (exit `0`); đột biến Phần XXXIV **`8/8`** (`baseline_ok=true`, exit `0`); bộ phân lô Stage 0 `prepare_rc_commits.py --dry-run` thoát **`0`** (`unclassified=[]`, `secret_hits=[]`, `overlap=[]`); **`0`** module Frontier nạp khi khởi động, đúng **`6`** MCP Eager Super-Tools, **`0`** trang bộ nhớ W→RX mặc định (`wx_enabled=false`, `dispatch="native_dll"`). Daemon sống `trust_shield_42e0e2fca059` (PID `20988`) hoàn toàn không bị chạm. |
| **2. Thăng hạng lên `Active` chính thức** | **THEO CỔNG (Giai đoạn 0 → 3 bắt buộc)** | Thực hiện tuần tự theo **Luật 3, Luật 6, Luật 7** của [UNIFICATION_DOCTRINE.md](../UNIFICATION_DOCTRINE.md): **(Stage 0)** Chạy kịch bản 5 lô commit sạch từ `prepare_rc_commits.py --print-commands` & kiểm chứng `git archive`; **(Stage 1)** Triển khai `Shadow` trên `win-desktop` + `svhome` bằng `ReleaseConductor.stage_from_wheel()` + `chimera_release_watcher.py --converge`; **(Stage 2)** Vượt đủ cửa sổ soak **24 giờ** (`0` đổi PID, `< 80 MiB`, `svhome < 55 MiB`), cài Intel PresentMon 2.6.x x64 và hoàn tất **`10/10` cặp `PresentMon P99`** trên AutoCAD 2027, và hiệu chỉnh CBF/Conformal Shield trên telemetry `svhome` thật 24h+; **(Stage 3)** Chỉ kích hoạt **7 năng lực Tầng A** (`tier_a_active_candidates`) và khóa cứng **13 động cơ Tầng B** (`tier_b_opt_in_only`, `tier_b_auto_activate_forbidden=true`). |

---

## Phần A — Tổng hợp các Khắc phục Gốc Pha 3 (RC1 → RC2)

Toàn bộ các khoảng trống vận hành, khả dụng, định tuyến trung thực và quản trị Luật 7 từ đợt kiểm toán RC1 đã được xử lý triệt để ở mức nguyên nhân gốc:

| Hạng mục & Tệp nguồn | Vấn đề tồn đọng ở RC1 | Giải pháp gốc đã nghiệm thu trong RC2 |
|---|---|---|
| **1. Đóng gói/nhận nhị phân native & nạp thẳng từ Wheel** ([release_conductor.py](../../chimera_tp/omega_spine/release_conductor.py)) | `_preserve_platform_binaries()` và `pack_release_payload()` bỏ sót `_axiom_numeric.{dll,so}`, `axiom_reactor.ptx`, và `chimera_genesis.py`; chưa có đường chuẩn hóa stage từ wheel đã xác minh SHA-256. | Mở rộng `_find_native_donor`, `_preserve_platform_binaries`, `stage_release`, `pack_release_payload`, `receive_release` để bảo toàn đủ `_chimera_core.{dll,so}`, `_axiom_numeric.{dll,so}`, `axiom_reactor.ptx`, `chimera_genesis.py`, và `bin/chimera-hook*` theo đúng hệ điều hành (chặn tuyệt đối trộn `.dll`/`.so` chéo OS) kèm biên nhận SHA-256 trong `RELEASE_MANIFEST.json`. Bổ sung **`ReleaseConductor.stage_from_wheel()`**: xác minh SHA-256 wheel, kiểm tra tag PEP 427, chặn path traversal/symlink/chéo OS, giải nén `chimera_tp/` + `chimera_genesis.py`, biên dịch trước `.pyc` (`compileall`), kiểm thử nạp biệt lập + bắt buộc đúng `6` MCP tools rồi mới `os.replace` nguyên tử. |
| **2. Tự động gỡ xung đột systemd, chống `IMMORTAL_MOLT`, gỡ giới hạn `PT72H` & `--audit-only`** ([chimera_release_watcher.py](../../scripts/chimera_release_watcher.py)) | (a) Drop-in `zzzzzzzzzz-quota-shield-20261129.conf` trên `svhome` đè `zz-workstation-active-release.conf`; (b) thiếu `CHIMERA_COMPACT_INDEX_CACHE=1` gây rò RSS và tự khởi động lại `IMMORTAL_MOLT`; (c) Windows `\ChimeraHyperDashboard` bị giới hạn `ExecutionTimeLimit=PT72H` và nội suy PowerShell không thoát nháy đơn; (d) probe HTTP chịu ảnh hưởng `HTTP_PROXY` và chỉ kiểm `tools >= 6`. | (a) Bổ sung `audit_linux_systemd_dropins()` phát hiện drop-in `WorkingDirectory=` đứng sau `zz-workstation-active-release.conf` (giữ nguyên drop-in không chứa `WorkingDirectory` như `zzzz-svhome-allocator.conf`) và `_apply_linux_systemd()` tự đổi tên xung đột thành `*.superseded_by_watcher`, ghi lại vào biên nhận hội tụ; (b) tự động biên dịch `.pyc` (`compileall`) và ghi `98-compact-index.conf` (`Environment=CHIMERA_COMPACT_INDEX_CACHE=1`); (c) `_build_windows_schtask_script()` thoát chuỗi bằng `_ps_single_quote`, đặt `$s.ExecutionTimeLimit = 'PT0S'` mà **giữ nguyên `Principal.LogonType = Interactive`** (Session 1 cho khóa GPU AutoCAD), và đợi tiến trình giữ cổng `9780` thoát hẳn trước khi gọi `Start-ScheduledTask`; (d) `_probe_health()` dùng `ProxyHandler({})`, siết cổng **đúng `mcp_tools == 6`**, **RSS `< 80,0 MiB`**, và báo cáo `session_id`/`same_session`; (e) bổ sung cờ **`--audit-only`** chỉ đọc xuất JSON. |
| **3. Bộ mã hóa LRC phân sọc mọi kích thước kèm SHA-256** ([lrc_diamond.py](../../chimera_tp/platform/frontier/lrc_diamond.py), [axiom_zero.py](../../chimera_tp/platform/frontier/axiom_zero.py)) | `Diamond` gốc chỉ làm việc trên từng khối đơn lẻ, chưa hỗ trợ payload đa KiB kèm xác thực toàn vẹn SHA-256 ở tầng gọi công khai. | Giữ nguyên `Diamond` tương thích ngược 100%; bổ sung **`StripedDiamond`** (`groups=6, k=8 → n=18, r=2`, kích thước `0 B..4 MiB`) dùng bảng nhân GF(256) `bytes.translate` + XOR theo khối: `encode_payload()`, `repair_payload_shard()` chỉ đọc đúng **2 mảnh hàng xóm cục bộ** (giảm `75%` I/O), và `recover_payload()` kiểm chặt `payload_sha256` (`ValueError("payload_sha256_mismatch")` khi giả mạo). Thực đo trên `16 KiB` thuần Python: mã hóa **`0,481 ms` (`32,48 MiB/s`)**, sửa 1 mảnh **`0,0138 ms`** (`2` mảnh đọc), phục hồi mất nhóm 3 nút **`0,6324 ms`**. Mở điều phối `axiom_lrc` (`encode_payload \| repair_payload_shard \| recover_payload`, chặn trần `256 KiB` hex JSON). |
| **4. Định tuyến trung thực Wildcard & Thiết bị CPU/GPU** ([hijack_engines.py](../../chimera_tp/platform/frontier/hijack_engines.py), [reactor_worker.py](../../chimera_tp/platform/frontier/reactor_worker.py), [axiom_zero.py](../../chimera_tp/platform/frontier/axiom_zero.py)) | Chưa có bộ định tuyến công khai tự chọn `python_re` vs `ntt_native` và tự chọn CPU native vs GPU dựa trên điểm cắt thực đo trên GTX 1650 + i5-11400. | Bổ sung **`wildcard_match_auto()`** (giữ nguyên `ntt_wildcard_match()` thuần NTT): định tuyến mẫu ngắn/có neo chữ (`m < 64` hoặc neo `>= 6` ký tự) sang `python_re` (`(?=...)` + `re.DOTALL`), và mẫu dài dày wildcard (`m >= 64`, tỉ lệ `? >= 0,20`, `n+m-1 <= 2^20`) sang `ntt_native` (tự rơi về `python_re` nếu thiếu thư viện native). Bổ sung **`recommend_device(kernel, arguments)`** (mở qua `axiom_silicon op="recommend_device"`): `ntt (rows*n <= 16384) → "cpu_native"`, `gemm (m*n*k <= 65536) → "cpu"`, `rays (>= 32)` / `polar (>= 16) → "gpu"`, và **luôn trả CPU với `reason="workstation_gpu_reserved"`** khi AutoCAD đang giữ khóa GPU. |
| **5. Mã hóa Luật 7 Phân tầng Thăng hạng ngay trong ABI** ([engine.py](../../chimera_tp/platform/frontier/engine.py)) | Quy tắc phân tầng Tầng A vs Tầng B trước đây chỉ nằm trong báo cáo Markdown, chưa xuất trực tiếp qua API trạng thái và ABI manifest. | Định nghĩa **`FRONTIER_PROMOTION_TIERS`** (**7** ứng viên `tier_a_active_candidates`, **13** động cơ `tier_b_opt_in_only`) và công bố `promotion_tiers` + **`tier_b_auto_activate_forbidden: true`** trong cả `ChimeraFrontierEngine.status()` lẫn `open_abi_manifest()`, bảo toàn nguyên vẹn `subsystems_total == 42`, `auto_activated: false` và `0` import lúc khởi động. |
| **6. Miễn nhiễm Proxy Loopback, Vệ sinh `.gitignore` & Bộ cắt Commit Stage 0** ([test_transcendence_systems.py](../../tests/test_transcendence_systems.py), [.gitignore](../../.gitignore), [prepare_rc_commits.py](../../scripts/prepare_rc_commits.py)) | Bộ hồi quy phải gõ tay `NO_PROXY=127.0.0.1,localhost` khi có proxy môi trường; `.gitignore` thiếu `.ruff_cache/`, `tasks/*.xml`, `*.prev`; chia 5 lô commit phải thao tác thủ công dễ sót tệp. | Dùng `ProxyHandler({})` trong toàn bộ cuộc gọi loopback của `test_transcendence_systems.py` (kiểm chứng trực tiếp với `HTTP_PROXY=http://127.0.0.1:1`, không đặt `NO_PROXY` → `13/13 passed`). Bổ sung `.ruff_cache/`, `tasks/*.xml`, `*.prev` vào `.gitignore`. Xây dựng **`scripts/prepare_rc_commits.py`** (100% chỉ đọc, stdlib thuần): tự phân toàn bộ `git status --porcelain=v1 -uall` vào đúng **5 lô rời nhau không chồng lấn**, tách riêng `clutter` + `excluded_interim_receipts`, quét bí mật tự động, và xuất lệnh PowerShell có chốt `$LASTEXITCODE` (`--print-commands`, không bao giờ chứa `git push`). |

---

## Phần B — Ma trận Nghiệm thu Toàn diện RC2

### B.1. Hai Wheel RC2 Chính thức (`dist/frontier-xxxvii/official-rc2/`) & Đối chiếu Bất biến

Hai wheel tiền gia cố (`workstation-priority/`) và hai wheel RC1 (`official-rc1/`) cùng báo cáo RC1 được xác minh giữ nguyên bất biến từng bit (SHA-256 khớp 100%).

| Gói RC2 | Nền tảng & Tag | Dung lượng (B) | SHA-256 (tính lại độc lập khớp 100%) | Đối chiếu checkout & ký hiệu ZIP | Bất biến nạp/bộ nhớ trong venv biệt lập (`python -I`) |
|---|---|---:|---|---|---|
| **RC2 Windows x64** ([wheel](../../dist/frontier-xxxvii/official-rc2/chimera_tp-18.0.0-py3-none-win_amd64.whl)) | Windows `29683`, CPython `3.11.7`, `py3-none-win_amd64` (`Root-Is-Purelib: false`) | `2.182.112` | `c113850832b5a9072c1f0f2eb19e633094810e51a5ef6ce322abae537f0f6994` | **`263/263`** khớp từng byte (`0` lệch, `259/259` `.py` + `chimera_genesis.py` `8.259 B` + `_chimera_core.dll` `273.920 B` + `_axiom_numeric.dll` `108.544 B` + `axiom_reactor.ptx` `30.302 B`) + `6` `.dist-info`, `0` tệp `.so`; đủ **9/9** nhóm ký hiệu RC2/RC1 | `dispatch="native_dll"`, `wx_enabled=false`, `wx_plans=[]`, `wx_plans_cache_len=0`, `imported_at_boot=[]`, **`6`** MCP tools, RSS lạnh/đỉnh/cuối **`39,82 / 49,67 / 48,41 MiB`** (`173` mẫu), GPU GTX 1650 `ok=true` (`VRAM 3106 → 3105 MiB`, `vram_retained_mb=0,0`, `worker.exited=true`) |
| **RC2 Linux x86-64** ([wheel](../../dist/frontier-xxxvii/official-rc2/chimera_tp-18.0.0-py3-none-linux_x86_64.whl)) | Ubuntu WSL2 `5.15.167.4`, glibc `2.39`, CPython `3.12.3`, `py3-none-linux_x86_64` (`Root-Is-Purelib: false`) | `2.021.840` | `4873ec46317cff23369b1dfab1d2a638a38a4b7b35cbbc500949353570d82353` | **`263/263`** khớp từng byte (`0` lệch, `259/259` `.py` + `chimera_genesis.py` `8.259 B` + `_chimera_core.so` `144.136 B` + `_axiom_numeric.so` `31.672 B` + `axiom_reactor.ptx` `30.302 B`) + `6` `.dist-info`, `0` tệp `.dll`; đủ **9/9** nhóm ký hiệu RC2/RC1 | `dispatch="native_dll"`, `wx_enabled=false`, `wx_plans=[]`, `wx_plans_cache_len=0`, `imported_at_boot=[]`, **`6`** MCP tools, RSS lạnh/đỉnh/cuối **`46,14 / 54,34 / 54,34 MiB`** (`642` mẫu) |

**Các chỉ số hiệu năng trọng yếu xác nhận lại trên RC2 (Windows / WSL2):**
- **Silicon Forge (`dispatch="native_dll"`, 0 W→RX):** GF64 trung vị **`0,0550 / 0,0420 ms`** (P95 `0,0972 / 0,1030 ms`); Affine **`0,0053 / 0,0045 ms`**; GPU GTX 1650 trên Windows xác nhận lại NTT `24×128` CPU native **`0,5653 ms`** nhanh hơn GPU call **`2,5696 ms`** (`4,55×`, `recommended_device="cpu_native"`), trong khi Ray–BVH GPU call **`2,8847 ms`** thắng CPU **`9,3704 ms`** (`3,25×`).
- **Wildcard NTT vs `python_re`:** Ngắn có neo (`m=15`, `67.616` ký tự): `python_re` **`0,9653 / 1,3987 ms`** vs NTT `6,2415 / 6,4508 ms` → `wildcard_match_auto` định tuyến `python_re`. Dài dày wildcard (`m=256`, `127` `?`, `65.536` ký tự): NTT **`6,4400 / 6,4387 ms`** thắng `python_re` `14,8475 / 10,4739 ms` (`2,31×` / `1,63×`) → `wildcard_match_auto` định tuyến `ntt_native`.
- **CBF / VDF / ORAM / LRC:** CBF `box_qp = 1,30 / 1,12 µs`, `coupled_qp = 3,40 / 2,76 µs`, `0` mẫu vượt ngưỡng; VDF RSA-2048 (`T=20.000`) chuẩn tắc `0 < y, pi <= N // 2` sinh chung thách thức `eff28703cb1320cafc5139ed99b2f97d` khớp từng bit giữa Windows (`404,89 ms / 0,4599 ms`, `880,4×`) và WSL2 (`396,27 ms / 0,4185 ms`, `947,0×`), bác bỏ **`10/10`** đột biến; ORAM `65.536` block đạt tỷ số gọn **`390,39×`**, MI `0,00139 / 0,00122 bit`; `StripedDiamond` `16 KiB` đạt **`32,48 MiB/s`** (`0,481 ms`) với sửa mảnh cục bộ `2` shard (`0,0138 ms`).

### B.2. Ma trận Cổng Kiểm thử Tích hợp RC2 (Tất cả exit `0`)

| Cổng kiểm thử | Lệnh thực thi chính xác | Kết quả thực đo | Exit | Biên nhận / SHA-256 |
|---|---|---|---:|---|
| **1. Wheel RC2 Windows (`--hardware`)** | `python scripts/verify_axiom_wheel.py --tools ... --pip ... --dist dist/frontier-xxxvii/official-rc2 --result tasks/axiom_zero_rc2_windows_20261203.json --receipt tasks/axiom_zero_rc2_package_windows_20261203.json --hardware` | `build=0`, `install=0`, `tests=0` (`9` ca hardening), `fallback=0`, `benchmark=0`; `263/263` khớp checkout | `0` | [pkg_win](../../tasks/axiom_zero_rc2_package_windows_20261203.json) (`a2eaa3b3...`) · [win](../../tasks/axiom_zero_rc2_windows_20261203.json) (`2a459c1d...`) |
| **2. Wheel RC2 Linux WSL2** | `wsl.exe -d Ubuntu --cd /mnt/e/DEV/chimera-tp -- python3 scripts/verify_axiom_wheel.py ... --dist dist/frontier-xxxvii/official-rc2 --result tasks/axiom_zero_rc2_wsl_20261203.json --receipt tasks/axiom_zero_rc2_package_wsl_20261203.json` | `build=0`, `install=0`, `tests=0` (`9` ca hardening), `fallback=0`, `benchmark=0`; `263/263` khớp checkout | `0` | [pkg_wsl](../../tasks/axiom_zero_rc2_package_wsl_20261203.json) (`bcbfbb1b...`) · [wsl](../../tasks/axiom_zero_rc2_wsl_20261203.json) (`8f847e67...`) |
| **3. Hồi quy 28 tệp Windows (không đặt `NO_PROXY`)** | `python -m pytest -q -rs --junitxml=tasks/axiom_zero_rc2_regression_20261203.xml <28 test files>` *(24 gốc + `test_axiom_hardening` + `test_release_rollout_hardening` + `test_frontier_rc2_polish` + `test_prepare_rc_commits`)* | **`224 passed, 4 skipped, 186 subtests passed`** trong `178,34 s` (JUnit: `tests="414", errors="0", failures="0", skipped="4"`, `28` module) | `0` | [regression XML](../../tasks/axiom_zero_rc2_regression_20261203.xml) (`ef39e488...`) |
| **4. Kiểm thử Linux WSL2 (`PeerGuard` + `Rollout` + `RC2 Polish`)** | `wsl.exe -d Ubuntu --cd /mnt/e/DEV/chimera-tp -- python3 -m unittest -v tests/test_peer_guard.py tests/test_release_rollout_hardening.py tests/test_frontier_rc2_polish.py` | **`28/28 passed`** (`9/9` PeerGuard + `10/10` Rollout Hardening + `9/9` RC2 Polish, `0` skip) trong `4,748 s` | `0` | [manifest RC2](../../tasks/axiom_zero_rc2_delivery_20261203.json) |
| **5. Bridge DurableORAM xuyên OS Windows ↔ WSL2** | `$env:CHIMERA_TEST_ORAM_WSL_DISTRO='Ubuntu'; python -m pytest -q -rs tests/test_axiom_storage.py::PathStorageTests::test_private_client_reopens_external_bucket_peer` | **`1 passed`** trong `15,54 s` | `0` | [manifest RC2](../../tasks/axiom_zero_rc2_delivery_20261203.json) |
| **6. Cổng Đột biến Phần XXXIV** | `python scripts/check_transcendence_mutations.py` | **`baseline_ok: true`**, `baseline_failures: {}`, **`killed: 8/8`** | `0` | [manifest RC2](../../tasks/axiom_zero_rc2_delivery_20261203.json) |
| **7. Tiền kiểm Watcher Chỉ đọc (`--audit-only`)** | `python scripts/chimera_release_watcher.py --audit-only` | `ok=true`, live PID `20988` (`trust_shield_42e0e2fca059`), `mcp_tools=6`, `rss_mib=31,69`, `same_session=true`, `logon_type="Interactive"`, bắt đúng cảnh báo `schtask:execution_time_limit_capped:PT72H` (sẽ tự gỡ sang `PT0S` khi `--converge`) | `0` | [manifest RC2](../../tasks/axiom_zero_rc2_delivery_20261203.json) |
| **8. Bộ cắt Commit Stage 0 (`--dry-run`)** | `python scripts/prepare_rc_commits.py --dry-run` | **`ok: true`**, `unclassified: []`, `secret_hits: []`, `clutter: []`, `overlap: []`, tách gọn `36` biên nhận tạm (`excluded_interim_receipts`), phủ đủ 5 lô (`71 + 32 + 27 + 33 + 36 = 199` tệp sạch, bao gồm trọn vẹn mọi biên nhận & báo cáo RC2) | `0` | [prepare_rc_commits.py](../../scripts/prepare_rc_commits.py) |
| **9. Kiểm toán Import & Daemon Sống Bất biến** | `audit_git_candidate(Path('.'))` + `GET http://127.0.0.1:9780/.well-known/chimera.json` + `POST /mcp tools/list` | **`0`** import nội bộ thiếu, **`0`** thư viện bên thứ ba bắt buộc (`9` tùy chọn có fallback); daemon sống `win-desktop` vẫn giữ nguyên **`trust_shield_42e0e2fca059`**, **PID `20988`** (`started_at: 2026-12-02T16:47:39+07:00`), `rss_mib=25,48`, `zero_weight_ok=true`, đúng **`6`** MCP tools | `0` | [manifest RC2](../../tasks/axiom_zero_rc2_delivery_20261203.json) |

---

## Phần C — Sổ tay Đưa lên Chính thức 4 Giai đoạn (Copy-Paste Go-Live Runbook)

```mermaid
flowchart LR
    S0["Stage 0: prepare_rc_commits.py + tag RC2 + git archive verify"] --> S1["Stage 1: stage_from_wheel() + watcher --converge (Win & svhome)"]
    S1 --> S2["Stage 2: Soak 24h + PresentMon 10/10 + svhome 24h CBF/ACI"]
    S2 --> S3["Stage 3: Active 7 Tang A, khoa Opt-In 13 Tang B (Luat 7)"]
    S1 -. "Loi cong 12s / tools!=6 / RSS>=80MiB" .-> RB["Tu dong & khan cap hoan tac < 30s ve trust_shield_42e0e2fca059"]
    S2 -. "Doi PID / P99 xau di / PeerGuard" .-> RB
    S3 -. "Auto-Rollback Luat 6" .-> RB
```

### Stage 0 — Chốt 5 Lô Commit Sạch & Kiểm chứng Tái dựng từ `git archive`

> [!IMPORTANT]
> Mọi lệnh dưới đây chỉ chạy **cục bộ**; KHÔNG tự chạy `git push` khi chưa có quyết định tường minh của người vận hành.

```powershell
# 1. Xác minh dry-run sạch 100% (unclassified=[], secret_hits=[], overlap=[]):
python scripts/prepare_rc_commits.py --dry-run | ConvertFrom-Json | Select-Object ok, slice_counts, unclassified, secret_hits, clutter, overlap

# 2. Xuất kịch bản PowerShell 5 lô commit có chốt $LASTEXITCODE và cổng pytest từng lô:
python scripts/prepare_rc_commits.py --print-commands | Set-Content -Path "$env:TEMP\stage0_rc2_commits.ps1" -Encoding UTF8
Get-Content "$env:TEMP\stage0_rc2_commits.ps1"

# 3. Chạy sau khi rà soát kịch bản (KHÔNG chứa git push):
& "$env:TEMP\stage0_rc2_commits.ps1"

# 4. Dọn 36 biên nhận tạm ngoài Git (di chuyển ra ngoài kho lưu trữ) và gắn tag RC2 bất biến:
git status --short
git tag -a v18.0.0-axiom-zero-rc2 -m "AXIOM-ZERO RC2: hardened rollout conductor/watcher, StripedDiamond, honest routing & Law-7 tiers"

# 5. Kiểm chứng tái dựng sạch từ git archive (không phụ thuộc working tree):
$cleanDir = "$env:TEMP\chimera-rc2-archive-verify"
Remove-Item -Recurse -Force $cleanDir -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Path $cleanDir | Out-Null
git archive --format=zip -o "$cleanDir\src.zip" v18.0.0-axiom-zero-rc2
Expand-Archive -Path "$cleanDir\src.zip" -DestinationPath "$cleanDir\src"
python "$cleanDir\src\scripts\build_axiom_numeric.py"
python "$cleanDir\src\scripts\build_axiom_ptx.py"
python "$cleanDir\src\scripts\verify_axiom_wheel.py" --tools "$env:TEMP\chimera-axiom-wheel-tools" --pip "C:\Program Files\Python311\Lib\ensurepip\_bundled\pip-23.2.1-py3-none-any.whl" --hardware --dist "$cleanDir\dist" --result "$cleanDir\win.json" --receipt "$cleanDir\win_pkg.json"
```

---

### Stage 1 — Triển khai `Shadow` Song song trên `win-desktop` & `svhome` (Bằng `stage_from_wheel` + Watcher đã gia cố)

Nhờ các khắc phục gốc trong RC2, **không còn cần chỉnh sửa thủ công** `zzzzzzzzzz-quota-shield-20261129.conf`, `98-compact-index.conf`, `compileall`, hay `ExecutionTimeLimit=PT0S` — `ReleaseConductor.stage_from_wheel()` và `chimera_release_watcher.py --converge` thực hiện trọn gói, có biên nhận SHA-256 và tự hoàn tác trong `<= 10 s` nếu sai lệch.

#### Bước 1.1 — Triển khai `Shadow` trên `win-desktop` (giữ `trust_shield_42e0e2fca059` làm đích hoàn tác)

```powershell
$EPOCH = "axiom_zero_rc2_20261203"
$WIN_WHL = "E:\DEV\chimera-tp\dist\frontier-xxxvii\official-rc2\chimera_tp-18.0.0-py3-none-win_amd64.whl"
$WIN_SHA = "c113850832b5a9072c1f0f2eb19e633094810e51a5ef6ce322abae537f0f6994"
$WIN_ROOT = "C:\Users\Admin\AppData\Local\chimera\releases"

# 1. Tiền kiểm chỉ đọc trước khi chạm daemon:
python scripts/chimera_release_watcher.py --audit-only --releases-root $WIN_ROOT --anchor-url http://127.0.0.1:9780

# 2. Stage nguyên tử từ wheel RC2 (xác minh SHA-256, chặn chéo OS, compileall, giữ chimera-hook.exe,
#    kiểm nạp biệt lập & đúng 6 MCP tools, rồi ghi DESIRED_RELEASE.json với rollback_epoch=trust_shield_42e0e2fca059):
python -c "import json; from pathlib import Path; from chimera_tp.omega_spine.release_conductor import ReleaseConductor; rc = ReleaseConductor(releases_root=Path(r'$WIN_ROOT'), active_release_dir=Path(r'$WIN_ROOT\trust_shield_42e0e2fca059')); res = rc.stage_from_wheel(r'$WIN_WHL', epoch='$EPOCH', expected_sha256='$WIN_SHA', verify=True, write_desired=True); print(json.dumps(res, indent=2)); assert res['ok']"

# 3. Chạy thử rồi hội tụ (tự đặt ExecutionTimeLimit='PT0S', giữ Interactive Session 1, kiểm tools==6 & RSS<80 MiB):
python scripts/chimera_release_watcher.py --converge --dry-run --releases-root $WIN_ROOT --anchor-url http://127.0.0.1:9780
python scripts/chimera_release_watcher.py --converge --releases-root $WIN_ROOT --anchor-url http://127.0.0.1:9780

# 4. Hậu kiểm chỉ đọc (bắt buộc clean=true, same_session=true, execution_time_limit='PT0S'):
python scripts/chimera_release_watcher.py --audit-only --releases-root $WIN_ROOT --anchor-url http://127.0.0.1:9780
```

#### Bước 1.2 — Triển khai `Shadow` trên `svhome` (tự động gỡ xung đột `zzzzzzzzzz-*` & bật `98-compact-index.conf`)

```powershell
$EPOCH = "axiom_zero_rc2_20261203"
$LIN_WHL = "E:\DEV\chimera-tp\dist\frontier-xxxvii\official-rc2\chimera_tp-18.0.0-py3-none-linux_x86_64.whl"
$LIN_SHA = "4873ec46317cff23369b1dfab1d2a638a38a4b7b35cbbc500949353570d82353"

# 1. Sao chép wheel RC2 và watcher RC2 lên svhome (chỉ ghi vào /tmp, chưa đụng daemon):
scp $LIN_WHL svhome:/tmp/chimera_tp-18.0.0-py3-none-linux_x86_64.whl
scp E:\DEV\chimera-tp\scripts\chimera_release_watcher.py svhome:/tmp/chimera_release_watcher_rc2.py
```

```bash
# 2. Thực thi trên svhome (tiền kiểm -> stage_from_wheel -> hội tụ tự gỡ drop-in xung đột + ghi 98-compact-index.conf):
ssh svhome '
set -euo pipefail
EPOCH="axiom_zero_rc2_20261203"
ROOT="$HOME/.local/share/chimera/releases"
WHL="/tmp/chimera_tp-18.0.0-py3-none-linux_x86_64.whl"
SHA="4873ec46317cff23369b1dfab1d2a638a38a4b7b35cbbc500949353570d82353"

# Tiền kiểm chỉ đọc (báo rõ zzzzzzzzzz-quota-shield-20261129.conf & thiếu CHIMERA_COMPACT_INDEX_CACHE):
python3 /tmp/chimera_release_watcher_rc2.py --audit-only --releases-root "$ROOT" --anchor-url http://127.0.0.1:9780

# Stage nguyên tử bằng ReleaseConductor RC2 ngay từ bên trong wheel (không phụ thuộc bản cũ):
PYTHONPATH="$WHL" python3 - "$ROOT" "$WHL" "$EPOCH" "$SHA" <<'"'"'PY'"'"'
import json, sys
from pathlib import Path
from chimera_tp.omega_spine.release_conductor import ReleaseConductor

root, whl, epoch, sha = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
rc = ReleaseConductor(releases_root=root, active_release_dir=root / "trust_shield_42e0e2fca059")
res = rc.stage_from_wheel(whl, epoch=epoch, expected_sha256=sha, verify=True, write_desired=True)
print(json.dumps(res, indent=2))
assert res["ok"], res
PY

# Cập nhật watcher RC2 và hội tụ: tự compileall, ghi 98-compact-index.conf, đổi tên drop-in xung đột sang
# *.superseded_by_watcher, ghi zz-workstation-active-release.conf, restart & kiểm tools==6 + RSS<80 MiB:
python3 /tmp/chimera_release_watcher_rc2.py --converge --releases-root "$ROOT" --anchor-url http://127.0.0.1:9780
python3 /tmp/chimera_release_watcher_rc2.py --audit-only --releases-root "$ROOT" --anchor-url http://127.0.0.1:9780
'
```

#### Bước 1.3 — Xác minh Đồng nhất Mã nguồn Hai Nút (T+0)

```powershell
$EPOCH = "axiom_zero_rc2_20261203"
python scripts/verify_node_source_parity.py --peer svhome --out "tasks/node_source_parity_$EPOCH.json"
```

---

### Stage 2 — Cửa sổ Soak 24 giờ & 3+1 Cổng Nghiệm thu Bắt buộc

Không được thăng hạng bất kỳ động cơ nào lên `Active` trước khi hoàn tất đủ các cổng dưới đây và lưu biên nhận có SHA-256:

1. **Cổng 1 — Soak RAM 24 giờ hai nút (`win-desktop` + `svhome`):**
   ```powershell
   $EPOCH = "axiom_zero_rc2_20261203"
   python scripts/monitor_daemon_budget.py --out "tasks/live_daemon_soak_$EPOCH.json" --release $EPOCH --rollout "tasks/workstation_rollout_$EPOCH.json" --windows-pid <WIN_PID> --linux-pid <LINUX_PID> --interval 120
   python scripts/check_daemon_soak.py "tasks/live_daemon_soak_$EPOCH.json" --rollout "tasks/workstation_rollout_$EPOCH.json"
   ```
   *Đạt khi:* exit `0` (`state == "passed"`), `>= 86.400 s`, **`0` lần đổi PID / `IMMORTAL_MOLT`**, đỉnh kernel `< 80,0 MiB` trên cả 2 nút, **`svhome` RSS `< 55,0 MiB`** nhờ `98-compact-index.conf`, khớp SHA-256 mã nguồn mỗi `3600 s`.
2. **Cổng 2 — AutoCAD 2027 tương tác (`10/10` cặp `PresentMon P99`):**
   *Tiền điều kiện:* cài **Intel PresentMon 2.6.x console x64** (`--v2_metrics --qpc_time_ms`).
   ```powershell
   $PM = "<DUONG_DAN_PresentMon-2.6.x-x64.exe>"
   $DWG = "C:\Program Files\Autodesk\AutoCAD 2027\Sample\Database Connectivity\Floor Plan Sample.dwg"
   node scripts/measure_cad_build.mjs preflight --presentmon $PM --out tasks/cad_rc2_preflight
   node scripts/measure_cad_build.mjs peer-preflight --service-p95-ms <LIMIT_MS> --out tasks/cad_rc2_peer
   node scripts/measure_cad_build.mjs run --service-p95-ms <LIMIT_MS> --pairs 10 --seconds 30 --presentmon $PM --dwg $DWG --out tasks/cad_rc2_10pair
   python scripts/bench_axiom_autocad.py --exe "C:\Program Files\Autodesk\AutoCAD 2027\accoreconsole.exe" --drawing $DWG --regens 48 --reserve --out tasks/axiom_zero_autocad_rc2.json
   ```
   *Đạt khi:* đủ `10/10` cặp AB/BA hợp lệ, P99 khung hình `acad.exe` không xấu hơn baseline, `0` khung khựng `> 50 ms` do tải GPU nền, `0` vi phạm `peer_guard`.
3. **Cổng 3 — Hiệu chỉnh CBF & Holdout Conformal Shield trên telemetry `svhome` thật 24h+:**
   Trích chuỗi nhiệt (`coretemp.Package id 0`), `MemAvailable`, `load1`, P95 `Radar`/`Tqouta` thật 24h+; hiệu chỉnh biên nhiễu CBF ở phân vị 99% (`0` vi phạm `< 70 °C`, `>= 2,5 GiB`, `load1 <= 1,8`) và kiểm chứng holdout độc lập ACI đạt bao phủ **`>= 93%`** (đích `95%`) mà không bão hòa chuyển duyệt.
4. **Cổng 4 *(Có điều kiện)* — Diễn tập `F:/ChimeraColdVault` & `Colab` (`348,92 CU`):**
   Chỉ bắt buộc nếu mở rộng `oram_store` / `StripedDiamond` (`lrc_diamond`) ra đĩa ngoài `F:/` hoặc Colab; nếu chưa gắn `F:/`, giữ `lrc_diamond` ở Tầng B và dùng `oram_store` cho kho bí mật cục bộ nhỏ (`N <= 4096`).

---

### Stage 3 — Thăng hạng `Active` Tầng A, Khóa `Opt-In` Tầng B (Luật 7) & Hoàn tác `< 30 giây`

Ma trận quản trị đã được mã hóa trực tiếp trong `FRONTIER_PROMOTION_TIERS` ([engine.py](../../chimera_tp/platform/frontier/engine.py#L41-L66)):

- **Tầng A — 7 ứng viên `Active` chính thức (chỉ bật sau khi đạt Stage 2):**
  1. `gpu_reservation` + `nvcuda_ptx_yield` *(sau Cổng 1 + Cổng 2; giữ Session 1 Interactive trên `win-desktop`)*
  2. `guarded_cas` *(sau Cổng 1; hardlink/symlink safe + chuẩn hóa `\\?\` NTFS)*
  3. `silicon_forge_native_dll` *(sau Cổng 1; cố định `dispatch="native_dll"`, `wx_enabled=False`)*
  4. `cbf_governor` *(sau Cổng 1 + Cổng 3; điều tiết mềm phía sau cầu chì cứng `peer_guard` + `safe_fallback_control`)*
  5. `conformal_shield` *(sau Cổng 1 + Cổng 3; holdout thật đạt bao phủ đích)*
  6. `oram_store_wal` *(sau Cổng 1; phạm vi cục bộ `N <= 4096` trong ngữ cảnh `with DurableORAM(...)`, mở rộng ngoài đĩa sau Cổng 4)*
- **Tầng B — 13 động cơ `Opt-In Only` (`tier_b_auto_activate_forbidden: true`, `auto_activated: false`, CẤM bật Active đại trà):**
  `sheaf_cohomology`, `wasserstein_fluid`, `noether_invariant`, `padic_cortex`, `propagator_mind`, `maxwell_demon`, `godel_engine` *(chỉ đề xuất `review-only`)*, `functor_os`, `session_pi`, `vdf_chronos`, `lrc_diamond` *(gồm `StripedDiamond`)*, `concolic_prover`, `ptx_reactor` *(chỉ dùng qua bộ định tuyến `recommend_device` khi vượt ngưỡng cắt CPU native & GPU không bị AutoCAD giữ)*.

#### Lệnh Hoàn tác Khẩn cấp `< 30 giây` về `trust_shield_42e0e2fca059` (Luật 6)

- **Hoàn tác `win-desktop` (`5–15 s`):**
  ```powershell
  $root = "C:\Users\Admin\AppData\Local\chimera\releases"
  $m = '{"schema":"chimera.desired_release.v1","epoch":"trust_shield_42e0e2fca059","rollback_epoch":"","health_endpoints":["/.well-known/chimera.json","/mcp"]}'
  Set-Content -Path "$root\.DESIRED_RELEASE.rb.tmp" -Value $m -Encoding UTF8
  Move-Item -Force "$root\.DESIRED_RELEASE.rb.tmp" "$root\DESIRED_RELEASE.json"
  python scripts/chimera_release_watcher.py --converge --releases-root $root --anchor-url http://127.0.0.1:9780
  ```
- **Hoàn tác `svhome` (`5–15 s`):**
  ```bash
  ssh svhome '
  set -euo pipefail
  DROPIN="$HOME/.config/systemd/user/chimera-hyper-daemon.service.d/zz-workstation-active-release.conf"
  printf "[Service]\nWorkingDirectory=%s/.local/share/chimera/releases/trust_shield_42e0e2fca059\n" "$HOME" > "$DROPIN"
  systemctl --user daemon-reload
  systemctl --user restart chimera-hyper-daemon.service
  '
  ```
- **Xác minh hậu hoàn tác (T+15 s — bắt buộc `trust_shield_42e0e2fca059`, `mcp_tools == 6`, `rss_mib < 60`):**
  ```powershell
  python scripts/chimera_release_watcher.py --audit-only --anchor-url http://127.0.0.1:9780
  python scripts/chimera_release_watcher.py --audit-only --anchor-url http://100.116.112.22:9780
  ```
