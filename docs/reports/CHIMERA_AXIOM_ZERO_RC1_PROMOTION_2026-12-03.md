# Nghiệm thu AXIOM-ZERO RC1 và Phương án Đưa lên Chính thức (Official Go-Live Promotion Plan)

**Ngày chốt:** `03/12/2026` · **Phiên bản:** `CHIMERA-TP 18.0.0` (`AXIOM-ZERO-RC1`) · **Nhánh:** `codex/workstation-integration-20261127` · **HEAD gốc:** `3aaae2a2ce8bc83838ca8757c1e80df7e964d7b3` (working tree đã gia cố P0–P2).

**Tài liệu nền & biên nhận chủ chốt:** [Học thuyết Hợp nhất CHIMERA-ONE](../UNIFICATION_DOCTRINE.md) · [Báo cáo nghiệm thu nền 03/12](CHIMERA_AXIOM_ZERO_2026-12-03.md) · [Manifest bàn giao RC1](../../tasks/axiom_zero_rc1_delivery_20261203.json) · [Báo cáo khảo sát vận hành thực địa](../../tasks/axiom_zero_rc1_ops_probe_20261203.json).

---

## Quyết định điều hành (GO / NO-GO)

| Cấp độ triển khai | Trạng thái | Căn cứ định lượng trực tiếp |
|---|---|---|
| **1. Nghiệm thu phần mềm & triển khai mức `Shadow` song song trên 2 nút (`win-desktop` + `svhome`)** | **ĐẠT (GO)** | **0** phát hiện P0/P1/P2 phần mềm còn mở; **2/2** wheel RC1 (`win_amd64` và `linux_x86_64`) khớp **263/263** tệp từng byte với checkout và đủ **7/7** mã gia cố bên trong kho nén ZIP; hồi quy Windows **25 tệp**: `198 passed, 4 skipped, 182 subtests passed` (`384` mục JUnit, exit `0`); Linux WSL2 PeerGuard **`9/9`** (exit `0`); bridge ORAM Windows↔WSL2 **`1/1`** (exit `0`); mutation Phần XXXIV **`8/8`** (`baseline_ok: true`, exit `0`); **`0`** module Frontier nạp lúc khởi động; đúng **`6`** MCP Eager Super-Tools; **`0`** trang bộ nhớ W→RX mặc định (`wx_enabled=false`, `dispatch="native_dll"`). |
| **2. Thăng hạng lên `Active` chính thức ngay lập tức** | **CHƯA ĐẠT (NO-GO — phải qua 4 Giai đoạn có cổng)** | Bắt buộc khép kín **5 điểm chặn thực địa** theo Luật 3, Luật 6 và Luật 7 của [UNIFICATION_DOCTRINE.md](../UNIFICATION_DOCTRINE.md): **(1)** Chốt 5 lô commit Git sạch & kiểm chứng tái dựng từ `git archive`; **(2)** Gỡ xung đột drop-in systemd `zzzzzzzzzz-quota-shield-20261129.conf` trên `svhome`, bật `CHIMERA_COMPACT_INDEX_CACHE=1` để chấm dứt vòng tự khởi động lại `IMMORTAL_MOLT`, bổ sung sao chép `_axiom_numeric.so` + `chimera_genesis.py` vào gói release `svhome`, và gỡ `ExecutionTimeLimit=72:00:00` trên `\ChimeraHyperDashboard`; **(3)** Đạt cửa sổ soak **24 giờ** `check_daemon_soak.py` (exit `0`, 0 đổi PID, `< 80 MiB`, `svhome < 55 MiB`); **(4)** Cài Intel PresentMon 2.6.x x64 và hoàn tất **`10/10` cặp `PresentMon P99`** trên `acad.exe` tương tác; **(5)** Hiệu chỉnh biên nhiễu CBF & kiểm định holdout độc lập cho Conformal Shield trên chuỗi telemetry thật 24h+ của `svhome` (cộng diễn tập vật lý `F:/ChimeraColdVault` + Colab nếu kích hoạt ORAM/LRC ngoài phạm vi cục bộ). |

---

## Phần A — Tổng hợp nghiệm thu RC1 đã gia cố (Windows x64 + Linux x86-64 WSL2)

### A.1. Xác minh độc lập hai wheel RC1 và tính bất biến của bản dựng trước

Cả hai wheel RC1 đều được dựng trong thư mục tạm, cài offline (`pip install --no-index --no-deps`) vào môi trường `venv` biệt lập (`python -I`), và kiểm tra độc lập bằng hàm băm SHA-256 cùng so khớp nhị phân từng tệp với checkout hiện tại. Hai wheel tiền gia cố trong `dist/frontier-xxxvii/workstation-priority/` (`d78507b8...` và `4c80f7dd...`) và biên nhận cũ [axiom_zero_delivery_20261203.json](../../tasks/axiom_zero_delivery_20261203.json) được giữ nguyên bất biến.

| Gói phát hành | Nền tảng & Tag | Dung lượng (byte) | SHA-256 (tính lại độc lập khớp 100%) | Đối chiếu mã nguồn & native | Bất biến nạp/bộ nhớ trong venv biệt lập |
|---|---|---:|---|---|---|
| **RC1 Windows x64** ([wheel](../../dist/frontier-xxxvii/official-rc1/chimera_tp-18.0.0-py3-none-win_amd64.whl)) | Windows build `29683`, CPython `3.11.7`, `py3-none-win_amd64` (`Root-Is-Purelib: false`) | `2.172.972` | `673a00b0e7a665d3d70f367f581335aa6b373034793f5d35ad39ede55691d752` | **`263/263`** khớp từng byte (`0` lệch) + `6` `.dist-info`; gồm `_chimera_core.dll` (`273.920 B`), `_axiom_numeric.dll` (`108.544 B`), `axiom_reactor.ptx` (`30.302 B`) | `dispatch="native_dll"`, `wx_enabled=false`, `wx_plans=[]`, `wx_plans_cache_len=0`, `imported_at_boot=[]`, **`6`** MCP tools, RSS lạnh/đỉnh/cuối **`39,71 / 49,43 / 48,86 MiB`** (150 mẫu @ 5 ms) |
| **RC1 Linux x86-64** ([wheel](../../dist/frontier-xxxvii/official-rc1/chimera_tp-18.0.0-py3-none-linux_x86_64.whl)) | Ubuntu WSL2 Linux `5.15.167.4`, glibc `2.39`, CPython `3.12.3`, `py3-none-linux_x86_64` (`Root-Is-Purelib: false`) | `2.012.703` | `2218abed51f95e2a170de038af9ffab1d7cac7bd995728a9f6699c2a293f0233` | **`263/263`** khớp từng byte (`0` lệch) + `6` `.dist-info`; gồm `_chimera_core.so` (`144.136 B`), `_axiom_numeric.so` (`31.672 B`), `axiom_reactor.ptx` (`30.302 B`) | `dispatch="native_dll"`, `wx_enabled=false`, `wx_plans=[]`, `wx_plans_cache_len=0`, `imported_at_boot=[]`, **`6`** MCP tools, RSS lạnh/đỉnh/cuối **`40,12 / 48,25 / 48,25 MiB`** (616 mẫu @ 5 ms) |
| *Đối chứng trước gia cố — Windows* ([wheel cũ](../../dist/frontier-xxxvii/workstation-priority/chimera_tp-18.0.0-py3-none-win_amd64.whl)) | `py3-none-win_amd64` (giữ nguyên) | `2.162.903` | `d78507b803c5040301095486559de5d80082146e1d40e39e0dd2401598b3ae47` | `263/263` ở mốc trước gia cố (bất biến) | Còn 6 trang W→RX mặc định (`gf64` P95 `17,06 ms`), chưa gia cố VDF/CBF/ORAM/GPU legacy |
| *Đối chứng trước gia cố — Linux* ([wheel cũ](../../dist/frontier-xxxvii/workstation-priority/chimera_tp-18.0.0-py3-none-linux_x86_64.whl)) | `py3-none-linux_x86_64` (giữ nguyên) | `2.002.633` | `4c80f7dde751e5a39c356e95d2e295a4e40666aa9060edb2badd86acac271eff` | `263/263` ở mốc trước gia cố (bất biến) | Còn 6 trang W→RX mặc định, chưa gia cố P0–P2 |

**Xác minh 7 dấu vết mã gia cố trực tiếp bên trong kho nén ZIP của CẢ HAI wheel RC1:**
1. [vdf_chronos.py](../../chimera_tp/platform/frontier/vdf_chronos.py): có đầy đủ chuẩn tắc nhóm thương `Z_N*/{+1,-1}` (`N // 2`, `min(y, N - y)`, `min(pi, N - pi)`). Bằng chứng RSA-2048 sinh ra trong biên nhận Windows và WSL2 khớp nhau từng bit (`challenge = eff28703cb1320cafc5139ed99b2f97d`) và thỏa mãn nghiêm ngặt `0 < y <= N // 2` lẫn `0 < pi <= N // 2`.
2. [cbf_governor.py](../../chimera_tp/platform/frontier/cbf_governor.py): bộ giải dual active-set Goldfarb–Idnani thay thế vòng lặp tổ hợp `combinations(rows, k)`, bổ sung `safe_fallback_control` khi `h < 0` hoặc `infeasible`.
3. [oram_store.py](../../chimera_tp/platform/frontier/oram_store.py): bảng SQLite chuẩn hóa chế độ `journal_mode=WAL`, mã hóa khóa bằng Windows DPAPI (`CryptProtectData`), và `_can_use_fast_tree()` kiểm tra `self.backend.__dict__` không bỏ qua instance override.
4. [nvcuda_ptx.py](../../chimera_tp/platform/nvcuda_ptx.py): bổ sung ngoại lệ `WorkstationGpuReservedError` và kiểm tra `workstation_gpu_reserved()` thống nhất cho cả nhánh legacy (`NvCudaPtxEngine`, `LiveDp4aPtxEngine`, `CudaWorkerEngine`).
5. [silicon_forge.py](../../chimera_tp/platform/frontier/silicon_forge.py): điều phối mặc định `dispatch="native_dll"`, `wx_enabled=False`, trì hoãn nạp `hijack_engines` xuống nhánh fallback để không làm chậm lần gọi lạnh đầu tiên.
6. [guarded_cas.py](../../chimera_tp/platform/guarded_cas.py): bổ sung `_canonical_path_matches()` chuẩn hóa tiền tố mở rộng Win32 `\\?\` / `\\?\UNC\` kết hợp kiểm tra `is_symlink()` để loại bỏ lỗi đua đa luồng NTFS mà vẫn chặn thoát thư mục/symlink.
7. [concolic_prover.py](../../chimera_tp/platform/frontier/concolic_prover.py): mở rộng toán học khoảng cho `/`, `//`, `%`, `&` cùng `_eq_possible()` và `_known_bits_expr()`.

**Đối chiếu toàn vẹn biên nhận RC1 (`11/11` khớp SHA-256):**
- Manifest tổng [axiom_zero_rc1_delivery_20261203.json](../../tasks/axiom_zero_rc1_delivery_20261203.json): SHA-256 `0bd6c8983ce6a55ef8d8ccace9e7eb764588703c7fa0956227c3f03a3e0e6873` (`ok: true`, `11/11` tệp trong `source_receipts` khớp SHA-256 thực tế trên đĩa, `0` sai lệch).
- Biên nhận đóng gói & chạy biệt lập: [package_windows](../../tasks/axiom_zero_rc1_package_windows_20261203.json) (`5a31f759...`) · [acceptance_windows](../../tasks/axiom_zero_rc1_windows_20261203.json) (`fd8505d5...`) · [package_wsl](../../tasks/axiom_zero_rc1_package_wsl_20261203.json) (`ce788e3d...`) · [acceptance_wsl](../../tasks/axiom_zero_rc1_wsl_20261203.json) (`3ac003b4...`).
- Biên nhận A/B NTT trung thực vs `python_re`: [ntt_windows](../../tasks/axiom_zero_rc1_ntt_windows_20261203.json) (`477a328d...`) · [ntt_wsl](../../tasks/axiom_zero_rc1_ntt_wsl_20261203.json) (`9f1a3cfc...`).
- Biên nhận khảo sát vận hành thực địa: [axiom_zero_rc1_ops_probe_20261203.json](../../tasks/axiom_zero_rc1_ops_probe_20261203.json) (`a750bf65...`).

---

### A.2. Tổng hợp kết quả kiểm thử hồi quy, đa nền tảng và đột biến (tất cả exit `0`)

| Cổng kiểm thử | Môi trường | Kết quả thực đo | Exit code | Biên nhận |
|---|---|---|---:|---|
| **Kiểm thử trong venv cài từ wheel Windows (`--hardware`)** | Windows CPython `3.11.7`, `python -I` | `build=0`, `install=0`, `tests=0` (`test_axiom_control`, `test_axiom_storage`, `test_axiom_hardening` — 9 ca), `fallback=0`, `benchmark=0`; cổng ghi `symbiont=numeric_gate, mcp=numeric_gate` | `0` | [package_windows](../../tasks/axiom_zero_rc1_package_windows_20261203.json) |
| **Kiểm thử trong venv cài từ wheel WSL2** | Ubuntu WSL2 CPython `3.12.3`, `python3 -I` | `build=0`, `install=0`, `tests=0` (gồm 9 ca `test_axiom_hardening`), `fallback=0`, `benchmark=0`; cổng ghi `symbiont=guarded_build_required, mcp=numeric_gate` | `0` | [package_wsl](../../tasks/axiom_zero_rc1_package_wsl_20261203.json) |
| **Bộ hồi quy 25 tệp Windows** (24 tệp nền + [test_axiom_hardening.py](../../tests/test_axiom_hardening.py)) | Windows host (`NO_PROXY=127.0.0.1,localhost`) | **`198 passed, 4 skipped, 182 subtests passed`** trong `163,10 s` (JUnit: `tests="384", errors="0", failures="0", skipped="4"`, `25` module kiểm thử) *(4 ca bỏ qua đúng nền tảng: 1 ca non-Windows reservation + 3 ca Linux-only PeerGuard)* | `0` | [axiom_zero_rc1_regression_20261203.xml](../../tasks/axiom_zero_rc1_regression_20261203.xml) |
| **PeerGuard Linux đầy đủ trên WSL2** | `wsl.exe -d Ubuntu` (`test_peer_guard.py`) | **`9/9 passed`** trong `0,086 s` (`0` skip — phủ đủ 3 ca receiver Linux bị bỏ qua trên Windows) | `0` | [delivery manifest](../../tasks/axiom_zero_rc1_delivery_20261203.json) |
| **Bridge DurableORAM xuyên hệ điều hành Windows ↔ WSL2** | `CHIMERA_TEST_ORAM_WSL_DISTRO=Ubuntu` | `test_private_client_reopens_external_bucket_peer`: **`1 passed`** trong `16,26 s` | `0` | [delivery manifest](../../tasks/axiom_zero_rc1_delivery_20261203.json) |
| **Cổng đột biến Phần XXXIV (`check_transcendence_mutations.py`)** | Windows host | **`baseline_ok: true`**, `baseline_failures: {}`, **`killed: 8/8`** (đủ 8/8 động cơ) | `0` | [delivery manifest](../../tasks/axiom_zero_rc1_delivery_20261203.json) |
| **Kiểm toán phụ thuộc & import (`audit_git_candidate`)** | Checkout hiện tại | **`0`** import nội bộ thiếu, **`0`** thư viện bên thứ ba bắt buộc, `9` thư viện tùy chọn có fallback (`_cffi_backend`, `embit`, `httptools`, `lz4`, `nacl`, `numpy`, `psutil`, `pypdf`, `wasmtime`) | `0` | [verify_clean_build.py](../../scripts/verify_clean_build.py) |

---

### A.3. Bảng đối chiếu Trước → Sau: Gia cố P0–P2

| Hạng mục & Tệp nguồn | Mức độ | Trước gia cố (kiểm toán 03/12) | Sau gia cố RC1 (đo kiểm chứng) | Trạng thái |
|---|---|---|---|---|
| **VDF tính duy nhất / chống giả mạo dấu** ([vdf_chronos.py](../../chimera_tp/platform/frontier/vdf_chronos.py)) | **P0** | Không lấy thương theo `{+1, -1}` → `(N - y, N - pi)` kèm `ell' = _prime(g, N - y, steps)` vượt qua `verify()==True` và sinh `beacon()` khác hẳn cho cùng `(seed, steps)`. | Chuẩn tắc `0 < y <= N // 2`, `0 < pi <= N // 2`, `gcd(y*pi, N)==1`, xác minh `res in (y, N - y)` và `ell == _prime(g, y, steps)`. Toàn bộ **4/4** biến thể giả mạo dấu bị `verify()==False` và bị `beacon()` từ chối bằng `ValueError`; RC1 Win/WSL xác minh **`0,4764 ms` / `0,3967 ms`**, bác bỏ **`10/10`** đột biến. | **ĐÃ ĐÓNG** |
| **Luồng GPU cũ bỏ qua khóa ưu tiên AutoCAD** ([gpu_reservation.py](../../chimera_tp/platform/gpu_reservation.py), [nvcuda_ptx.py](../../chimera_tp/platform/nvcuda_ptx.py)) | **P1** | Chỉ AXIOM `reactor_worker` kiểm tra event; `NvCudaPtxEngine` / `LiveDp4aPtxEngine` cũ vẫn chạy đè khi AutoCAD đang giữ GPU. | `WorkstationGpuReservedError` thống nhất: cả AXIOM `reactor_worker`, `NvCudaPtxEngine.run_vec_dot_kernel`, `LiveDp4aPtxEngine.run_ozaki_dp4a_mod_gemv` và `CudaWorkerEngine` đều lập tức hoãn (`status="deferred"`, `reason="workstation_gpu_reserved"`, `vram_retained_mb=0,0`, `lease_active=False`). | **ĐÃ ĐÓNG** |
| **Trang bộ nhớ W→RX mặc định & độ trễ lạnh GF64** ([silicon_forge.py](../../chimera_tp/platform/frontier/silicon_forge.py), [wx_arithmetic.py](../../chimera_tp/platform/frontier/wx_arithmetic.py)) | **P1** | Bật 6 trang shellcode W→RX mặc định; P95 GF64 Windows `17,0617 ms` (lần gọi lạnh `14,65 ms`). | Điều phối mặc định qua `_axiom_numeric.{dll,so}` (`dispatch="native_dll"`, **`wx_enabled=False`**, `wx_plans=[]`, `wx_arithmetic._PLANS={}` — **0 trang W→RX**). GF64 Windows giảm từ `0,1007 ms` (P95 `17,0617 ms`) → **`0,0463 ms`** (**P95 `0,1053 ms`**, giảm **162×** đuôi P95); WSL2 **`0,0388 ms`** (P95 `0,0857 ms`); `use_wx=True` tùy chọn vẫn khớp từng bit. | **ĐÃ ĐÓNG** |
| **CBF 4D trường hợp xấu nhất & tín hiệu phục hồi an toàn** ([cbf_governor.py](../../chimera_tp/platform/frontier/cbf_governor.py)) | **P2** | Vét cạn `combinations(rows, k)` tới `k=4` → `166,935 ms` trên bài toán 4D/12-ràng buộc vô nghiệm; khi `h < 0` không có vector dự phòng. | Bộ giải dual active-set Goldfarb–Idnani: 4D/12 vô nghiệm đối song **`0,050 ms`** (**3.345×**), 4D/12 vô nghiệm tinh vi **`0,361 ms`** (**462×**), 4D/6 khả thi **`0,279 ms`**; `120/120` ca KKT sai số `<= 2,04 × 10⁻¹⁵`; giữ đường nhanh `box_qp = 1,20 / 1,09 µs`, `coupled_qp = 3,20 / 2,55 µs` (Win/WSL); thêm `safe_fallback_control=[0.0]*n` khi `h < 0` hoặc `infeasible`. | **ĐÃ ĐÓNG** |
| **DurableORAM độ trễ ghi `N=4096` & khóa lưu tĩnh** ([oram_store.py](../../chimera_tp/platform/frontier/oram_store.py)) | **P2** | Ghi/đọc lại toàn bộ JSON `positions` + `versions` 3 lần mỗi truy cập → `41,54 ms/truy cập` ở `N=4096`; khóa lưu dạng thô. | Bảng SQLite chuẩn hóa chế độ WAL (`O(log N)` dòng/truy cập) + bảo vệ khóa Windows DPAPI (`CryptProtectData`, fallback `"raw"` ngoài Windows) + di trú tự động v1→v2 + giữ chuẩn instance monkeypatch: **`1,267 ms` trung vị / `2,255 ms` P95** trong phiên `with DurableORAM(...)` (**nhanh 32,8×**; gọi lẻ tự mở/đóng `23,48 ms` không để lọt tay cầm tệp `WinError 32`). | **ĐÃ ĐÓNG** |
| **Cạnh tranh đa luồng CAS trên NTFS & tiền tố Win32** ([guarded_cas.py](../../chimera_tp/platform/guarded_cas.py)) | **P1** | Cạnh tranh `os.link`/`os.replace` trên Windows khiến `Path.resolve()` đôi khi trả `\\?\C:\...` gây lỗi giả `unsafe_cas_path` hoặc mất toàn vẹn dưới tranh chấp link. | Xuất bản an toàn hardlink/fallback + `_canonical_path_matches()` chuẩn hóa `\\?\` / `\\?\UNC\` kèm kiểm tra `is_symlink()`. Qua **`20×`** stress `test_axiom_hardening.py` và **`30×16` luồng** (480 phiên xuất bản đồng thời) với `0` lỗi. | **ĐÃ ĐÓNG** |
| **Độ trung thực benchmark GPU & Wildcard NTT** ([axiom_silicon_bench.py](../../chimera_tp/platform/frontier/axiom_silicon_bench.py), [compare_axiom_ntt_wheels.py](../../scripts/compare_axiom_ntt_wheels.py)) | **P2** | Chỉ so GPU NTT với Python thuần; chỉ so NTT wildcard với NTT cũ mà bỏ qua `re.finditer`. | Công bố đầy đủ `cpu_native` bên cạnh `cpu_python` và `gpu_call`/`gpu_kernel` (kèm `recommended_device`), và so song song NTT với `python_re` trên cả ca ngắn có neo lẫn ca dài dày wildcard (chi tiết tại A.4). | **ĐÃ ĐÓNG** |
| **Cổng đột biến che giấu nền lỗi & miền cắt tỉa Concolic** ([check_transcendence_mutations.py](../../scripts/check_transcendence_mutations.py), [concolic_prover.py](../../chimera_tp/platform/frontier/concolic_prover.py)) | **P2** | Script mutation không kiểm tra nền trước khi chèn lỗi; Concolic trả `inconclusive` với `%`, `&`, `//`. | Bắt buộc kiểm tra nền xanh trước (`baseline_ok: true`, `8/8` killed). Concolic tìm phản ví dụ xác thực cho `x % 10000`, `x & 16383`, `x // 100` trong `< 1 ms` (`8–22` phép thử) với `0` vi phạm soundness qua `13.000` phép fuzz; `10/10` bài chuẩn trong RC1 (`0,063–0,263 ms` Win / `0,054–0,235 ms` WSL). | **ĐÃ ĐÓNG** |

---

### A.4. Benchmark trung thực: CPU Native vs GPU GTX 1650 và Wildcard NTT vs `python_re`

#### 1. Đối sánh CPU Python vs CPU Native C DLL vs GPU GTX 1650 (RC1 Windows — [axiom_zero_rc1_windows_20261203.json](../../tasks/axiom_zero_rc1_windows_20261203.json))

*Phần cứng đo:* `Intel Family 6 Model 167` (`i5-11400`, AVX-512F/BW, GFNI) + `NVIDIA GeForce GTX 1650` (SM 7.5, 4.096 MiB, driver 621.01). VRAM toàn card trước/sau **`1.323 → 1.323 MiB`**; worker tự nhả sau `2,032 s` rảnh (`lease_active=false`, `cached_kernels=[]`, `vram_retained_mb=0,0`, `worker.exited=true`, đỉnh RAM tiến trình worker biệt lập `149.999.616 B` = `143,05 MiB`).

| Bài toán (kích thước lô) | CPU Python (ms) | CPU Native DLL (ms) | GPU Kernel thuần (ms) | GPU Call đầu-cuối ấm (ms) | Kết luận thiết bị trung thực |
|---|---:|---:|---:|---:|---|
| **NTT theo lô (`24 × 128`)** | `3,9015` | **`0,5831`** | `0,0398` | `2,3613` | **`cpu_native` thắng `4,05×`** (`gpu_vs_cpu_native_ratio = 4,05`, `recommended_device = "cpu_native"`). Chi phí IPC + copy lớn hơn toàn bộ phép tính trên CPU native ở cỡ nhỏ. |
| **GEMM số dư (`24 × 64 × 20`)** | **`3,1843`** | — | `0,3570` | `3,6616` *(lần lạnh `138,8631`)* | **CPU thắng** ở cỡ lô nhỏ; không đẩy GEMM cỡ nhỏ xuống worker GPU. |
| **Ray–BVH giao tia–hộp** | `10,2532` | — | `0,1833` | **`2,2330`** | **GPU thắng `4,59×`** ngay cả khi tính đủ chi phí gọi worker ấm. |
| **Polar SCL (`32` khung, 1 dấu sai/khung)** | — | — | `0,2915` | **`1,8663`** | Khôi phục đúng **`32/32`** khung trên GPU. |

#### 2. Đối sánh Wildcard NTT (wheel XXXIV cũ vs RC1 mới) và `python_re` ([ntt_windows](../../tasks/axiom_zero_rc1_ntt_windows_20261203.json) · [ntt_wsl](../../tasks/axiom_zero_rc1_ntt_wsl_20261203.json))

Thứ tự đo xen kẽ `before → after → after → before`, làm nóng 1 lượt/tiến trình, kiểm khớp 100% vị trí trùng với biểu thức chính quy chuẩn.

| Trường hợp & Đặc trưng mẫu | Nền tảng | NTT cũ XXXIV (ms) | NTT RC1 mới (ms) | `python_re` (ms) | Tăng tốc vs NTT cũ | Tỉ số NTT vs `python_re` | Bên thắng thực tế |
|---|---|---:|---:|---:|---:|---:|---|
| **Ngắn có neo chữ** (`2.113` ký tự, `m=15`, `5` dấu `?`, `61` khớp) | Windows | `55,5595` | `0,1477` | **`0,04665`** | `376,2×` | `0,316×` (`re` nhanh `3,17×`) | **`python_re`** |
| **Ngắn có neo chữ** (`2.113` ký tự, `m=15`, `5` dấu `?`, `61` khớp) | WSL2 | `48,8430` | `0,1571` | **`0,03437`** | `310,9×` | `0,219×` (`re` nhanh `4,57×`) | **`python_re`** |
| **Ngắn có neo chữ dài văn bản** (`67.616` ký tự, `m=15`, `5` `?`, `1.952` khớp) | Windows | `2.896,4613` | `6,2898` | **`1,0567`** | `460,5×` | `0,168×` (`re` nhanh `5,95×`) | **`python_re`** |
| **Ngắn có neo chữ dài văn bản** (`67.616` ký tự, `m=15`, `5` `?`, `1.952` khớp) | WSL2 | `2.681,9929` | `7,0504` | **`0,9456`** | `380,4×` | `0,134×` (`re` nhanh `7,46×`) | **`python_re`** |
| **Đối kháng dài dày wildcard** (`65.536` ký tự, `m=256`, `127` `?`, `64` khớp) | Windows | `2.452,3131` | **`6,2491`** | `14,4645` | `392,4×` | **`2,315×`** | **`ntt`** |
| **Đối kháng dài dày wildcard** (`65.536` ký tự, `m=256`, `127` `?`, `64` khớp) | WSL2 | `2.090,9453` | **`6,3106`** | `10,9083` | `331,3×` | **`1,729×`** | **`ntt`** |

**Ý nghĩa điều phối:** Không thay thế đại trà `re` bằng NTT cho mẫu ngắn có chuỗi chữ cố định; chỉ định tuyến sang NTT native khi mẫu dài và mật độ wildcard cao (hoặc cần độ phức tạp độc lập với mẫu lặp quay lui).

#### 3. Các chỉ số nghiệm thu bổ sung của 6 động cơ còn lại trên RC1 (Windows / WSL2)

- **CBF Governor:** `600` nhịp mô phỏng nhiệt–RAM–load đạt `0` mẫu vượt ngưỡng (so với `34` ở hysteresis), `+10,64%` đơn vị công (`475,76` vs `430,0`), nhiệt đỉnh `69,99375 °C`, RAM trống tối thiểu `2,6248 GiB`, `load` đỉnh `1,7144`. Thời gian chiếu `box_qp`: `1,20 / 1,09 µs`; `coupled_qp`: `3,20 / 2,55 µs`; `init_and_coupled_qp`: `9,80 / 8,13 µs`.
- **Conformal Shield (ACI):** Trên `4.800` mẫu tổng hợp đổi chế độ, bao phủ Gaussian là `40,21%`, ACI nhiệt và quota đều đạt **`95,02%`** (đích `95%`, `5` khoảng không bị chặn); ngưỡng tự nhận `0,95` hạ tỷ lệ lỗi tự nhận từ `6,526%` (`232/3.555`) xuống **`2,0625%`** (`66/3.200`), chuyển duyệt `1.600/4.800`, bao phủ tập quyết định **`98,625%`**.
- **Path ORAM:** Cây `1.024` block (`4.096` truy cập) hạ thông tin tương hỗ từ `0,8256 bit` xuống **`0,00118 bit`** (Windows, `χ² = 6,71`, df=15) và **`0,00097 bit`** (WSL2, `χ² = 5,50`), đỉnh stash payload `136 B`. Cây `65.536` block truyền `10.744 B/truy cập`, gọn hơn **`390,39×`** so với quét đủ `4.194.304 B`.
- **Session-π:** Mô hình hợp lệ (`25` trạng thái, `3` trạng thái kết thúc) biên dịch trung vị **`0,1864 ms`** (Win) / **`0,1067 ms`** (WSL2); bắt gọn `3/3` biến thể lỗi (`lease_leak`, `message_mismatch`, `deadlock`) trong `0,012–0,131 ms` (Win) / `0,010–0,094 ms` (WSL2).
- **VDF Chronos (`T=20.000`, RSA-2048):** Windows chứng minh `423,58 ms` / xác minh `0,4764 ms` (tỉ số **`889,1×`**, P95 `0,5553 ms`); WSL2 chứng minh `407,76 ms` / xác minh `0,3967 ms` (tỉ số **`1.028,0×`**, P95 `0,5626 ms`); bác bỏ `10/10` đột biến.
- **LRC Diamond (`n=18, k=8, d=8, r=2`):** Sửa 1 shard đọc `2` thay vì `8` mảnh (**giảm `75%`**); phục hồi 3 nhóm mất nút; trên 6 lỗi vượt bán kính giải mã duy nhất của Reed–Solomon (`5`), LRC khôi phục đúng qua `243` giả thuyết trong **`98,54 ms`** (Win) / **`69,83 ms`** (WSL2).
- **Concolic Prover:** `10/10` phản ví dụ xác nhận độc lập bởi Python oracle, trung vị `0,0625–0,2632 ms` (Win) / `0,0543–0,2347 ms` (WSL2); `0` ca bị bỏ lọt ở cổng ghi.

---

## Phần B — Hiện trạng vận hành thực địa hai nút (`win-desktop` & `svhome`) và Vệ sinh Git

Toàn bộ dữ liệu dưới đây được thu thập hoàn toàn ở chế độ **chỉ đọc** ([axiom_zero_rc1_ops_probe_20261203.json](../../tasks/axiom_zero_rc1_ops_probe_20261203.json)) kết hợp kiểm tra beacon hậu chạy lúc `07:19–07:22+07:00`.

### B.1. Nút `win-desktop` (Windows 11, Controller) — Xác nhận bất biến & đồng nhất Session ID

- **Không bị nhiễu bởi quá trình dựng/kiểm thử RC1:** Live daemon vẫn phục vụ nguyên bản `trust_shield_42e0e2fca059` (`v18.0.0`), giữ nguyên **PID `20988`** (`started_at: 2026-12-02T16:47:39+07:00`), `runtime_source_dir = C:/Users/Admin/AppData/Local/chimera/releases/trust_shield_42e0e2fca059`, RSS hiện thời `17,69–22,24 MiB`, **Peak RSS `75,94 MiB`** (chỉ còn `4,06 MiB` đệm dưới trần `80 MiB`), `17/19` cartridge hoạt động, `6` MCP tools.
- **Đồng nhất Windows Terminal Session ID (`Local\` vs `Global\`):**
  - Thực đo Win32: `ProcessIdToSessionId(20988) == 1` và `reservation_diagnostics()["session_id"] == 1` (**`same_session: true`**).
  - Nguyên nhân: ScheduledTask `\ChimeraHyperDashboard` đang cấu hình `Logon Mode: Interactive only` chạy dưới tài khoản `Admin` (`pythonw.exe -m chimera_tp daemon`).
  - **Tác động kỹ thuật:** Event `Local\ChimeraTP.WorkstationGpuReservation.v1` **nhìn thấy trực tiếp** giữa tiến trình người dùng (`acad.exe`, `accoreconsole.exe`) và daemon/worker mà **không cần đặc quyền `SeCreateGlobalPrivilege`** hay tạo `Global\`.
  - **Bất biến bắt buộc:** CẤM chuyển `\ChimeraHyperDashboard` sang dịch vụ Session 0 hoặc chế độ *"Run whether user is logged on or not"* khi chưa bổ sung cấp quyền tạo `Global\` kèm DACL tường minh.
- **Hai cảnh báo vận hành trên `win-desktop`:**
  1. `\ChimeraHyperDashboard` đang đặt **`ExecutionTimeLimit = 72:00:00`** (và `Stop On Battery Mode`). Nếu daemon đã chạy > 48h trước khi mở cửa sổ soak 24h, Task Scheduler sẽ chủ động giết tiến trình và làm hỏng bài soak. **Bắt buộc gỡ `ExecutionTimeLimit` về `PT0S` (không giới hạn)** trước Giai đoạn 1.
  2. Chưa cài ScheduledTask watcher tự động trên Windows (`watcher_task_installed: false`); hiện chuyển đổi bằng lệnh tay `scripts/chimera_release_watcher.py --converge` hoặc HTTP `ReleasePromoteEngine`. `V:\releases` đang giữ sẵn **`11`** gói hoàn tác lịch sử.

### B.2. Nút `svhome` (Linux 24/7, `i5-4300U` 2C/4T, 10,61 GiB RAM) — Ba điểm chặn thực địa vừa phát hiện

- **Sức khỏe phần cứng:** Uptime `34,4` ngày, CPU package **`46,0 °C`** (`coretemp.Core 0 = 45 °C`, `Core 1 = 46 °C`; kênh `acpitz.temp6_input = 114,0 °C` là cảm biến ACPI tĩnh không nối mạch trùng khít mốc 02/12), `MemAvailable = 7,09 / 10,61 GiB`, `load1 = 0,16`, đĩa `/` và `/home` trống `31,11 / 108,81 GiB`, Python `3.14.4`, `216/216` `.pyc` (100%), cờ phần cứng `native=true, avx2=true, avx512f=false, gfni=false`. Đã bật jemalloc qua `zzzz-svhome-allocator.conf` (`LD_PRELOAD=libjemalloc.so.2`, `PYTHONMALLOC=malloc`, `narenas:1,dirty_decay_ms:500,tcache:false`, `MemoryHigh=85M`). Đang có `6` bản release dưới `/home/svhome/.local/share/chimera/releases/`.

> [!CAUTION]
> **Ba điểm chặn thực địa trên `svhome` BẮT BUỘC xử lý trước khi chạy Giai đoạn 1 (nếu bỏ qua, quá trình triển khai Shadow và soak 24h chắc chắn thất bại):**
>
> 1. **Xung đột thứ tự drop-in systemd (`zzzzzzzzzz-quota-shield-20261129.conf` đè `zz-workstation-active-release.conf`):**
>    - `chimera-release-watcher.path` (đang `enabled/active`) gọi [chimera_release_watcher.py](../../scripts/chimera_release_watcher.py#L61), ghi `WorkingDirectory` mới vào `zz-workstation-active-release.conf`.
>    - Tuy nhiên thư mục `~/.config/systemd/user/chimera-hyper-daemon.service.d/` đang chứa tệp `zzzzzzzzzz-quota-shield-20261129.conf` đứng **sau** theo thứ tự từ điển, ghim cố định `WorkingDirectory=.../trust_shield_42e0e2fca059`. Systemd áp dụng tệp sau cùng nên mọi đợt chuyển release qua watcher sẽ khởi động lại vào bản cũ, trượt cổng kiểm tra epoch trong 12 giây và tự hoàn tác.
>    - **Khắc phục:** Xóa (hoặc đổi tên thành `99-previous-release.conf`) tệp `zzzzzzzzzz-quota-shield-20261129.conf` trước khi ghi `DESIRED_RELEASE.json`.
> 2. **Thiếu `CHIMERA_COMPACT_INDEX_CACHE=1` gây rò dần RSS và kích hoạt tự tái sinh `IMMORTAL_MOLT` (vỡ cổng soak 24h):**
>    - Trong môi trường tiến trình live, **`CHIMERA_COMPACT_INDEX_CACHE` đang là `null`**. Mốc khảo sát `07:11` ghi PID `1931117` có `VmRSS = 60,33 MiB` (vượt mục tiêu `< 55 MiB` là `5,33 MiB`), `VmHWM = 66,53 MiB`, cgroup `MemoryPeak = 85,47 MiB`.
>    - Xác minh hậu chạy lúc `07:20` + `journalctl --user` chứng minh daemon `trust_shield_42e0e2fca059` **không bị bầy đàn tác động** nhưng đã **tự động gửi `SIGTERM` tái sinh qua cơ chế `IMMORTAL_MOLT`** ([substrate.py](../../chimera_tp/platform/substrate.py#L566-L586), kích hoạt khi RSS bám `>= 76 MiB` trong 5 nhịp liên tiếp) tới **2 lần trong 14 giờ**: lúc `02:46:18` (sau `9h58m`, cgroup peak `85,4M`, swap `63,4M`, PID `1767502 → 1931117`) và lúc `07:13:05` (sau `4h26m`, cgroup peak `85,4M`, swap `62,2M`, PID `1931117 → 1995177`, kéo RSS tạm về `54,21 MiB` / peak `55,03 MiB`).
>    - Vì [check_daemon_soak.py](../../scripts/check_daemon_soak.py) bắt buộc **`0` đổi PID và đỉnh `< 80 MiB` suốt `86.400 s`**, bắt buộc tạo drop-in `98-compact-index.conf` đặt `Environment=CHIMERA_COMPACT_INDEX_CACHE=1` (giới hạn `CodeSearchIndex` SQLite `PRAGMA cache_size=-384` = `384 KiB`) trước Giai đoạn 1.
> 3. **Khoảng trống sao chép nhị phân native của `ReleaseConductor`:**
>    - [release_conductor.py](../../chimera_tp/omega_spine/release_conductor.py#L267-L286) và [dòng 472](../../chimera_tp/omega_spine/release_conductor.py#L472) loại bỏ toàn bộ tệp `.so`/`.dll` khi đóng gói truyền qua mạng và chỉ bảo toàn `_chimera_core.so` + `bin/chimera-hook` từ release cũ (chưa sao chép `_axiom_numeric.so` mới và không chép `chimera_genesis.py` nằm ngoài `chimera_tp/`).
>    - **Khắc phục:** Khi dựng thư mục epoch RC1 trên `svhome`, giải nén/chép tường minh `chimera_tp/platform/frontier/_axiom_numeric.so` (`31.672 B`) và `chimera_genesis.py` từ [wheel Linux RC1](../../dist/frontier-xxxvii/official-rc1/chimera_tp-18.0.0-py3-none-linux_x86_64.whl) đã xác minh SHA-256 trước khi chạy `compileall` và hội tụ.

### B.3. Mức sẵn sàng công cụ phần cứng thực địa

| Thành phần | Trạng thái | Chi tiết thực đo | Hành động bắt buộc |
|---|---|---|---|
| **AutoCAD 2027** (`acad.exe`, `accoreconsole.exe`) | **SẴN SÀNG** | Có đủ `C:/Program Files/Autodesk/AutoCAD 2027/acad.exe`, `accoreconsole.exe` và bản vẽ mẫu `Floor Plan Sample.dwg` (cùng bản cài AutoCAD 2026). | Dùng trực tiếp cho Cổng 2 (Giai đoạn 2). |
| **Colab CLI & Bridge** | **SẴN SÀNG** | `C:\Users\Admin\.local\bin\colab.EXE` hoạt động qua daemon sống (`http://127.0.0.1:9780/v1/vgpu/colab/status`), số dư **`348,92 CU`**, `0` phiên hoạt động, trạng thái `AUTO:SLEEP`, chính sách `protect_workstation=true`, `default_gpu_profile="T4"`. | Sẵn sàng diễn tập có khai báo ngân sách CU. |
| **DevDrive `V:/`** | **SẴN SÀNG** | Đã gắn, `V:\releases` đang chứa `11` gói hoàn tác lịch sử. | Giữ làm vùng lưu gói hoàn tác cục bộ của `ReleasePromoteEngine`. |
| **Intel PresentMon 2.6.x x64** | **THIẾU** | Không có biến `PRESENTMON`, không có trên `PATH`, chưa có `%TEMP%\chimera-performance-tools\PresentMon-2.6.0-x64.exe`. | **Cài PresentMon 2.6.x console x64** (hỗ trợ `--v2_metrics --qpc_time_ms`) trước Cổng 2 (Giai đoạn 2). |
| **`F:/ChimeraColdVault`** | **CHƯA GẮN** | Hệ thống hiện chỉ gắn `C:/`, `D:/`, `E:/`, `V:/`. | Gắn ổ vật lý `F:/` nếu muốn chạy Cổng 4 để đưa ORAM/LRC ColdVault vào vận hành thực; nếu chưa gắn, giữ ORAM ở kho bí mật cục bộ nhỏ và giữ LRC ở Tầng B. |

### B.4. Vệ sinh Git, Kiểm toán bí mật và Bảng phân lô 5 Commit sạch

- **Hiện trạng working tree (`git status --porcelain=v1 -uall`):** `229` mục chưa ignore = `42` tệp sửa đổi + `187` tệp mới (gồm `224` mục tại snapshot khảo sát `ops-readiness` + `4` biên nhận RC1 cuối + báo cáo này).
- **Quét rò rỉ bí mật (`219` tệp văn bản):** **`0` khóa/token thật**. Ba chuỗi khớp regex (`sk-1234567890...`) tại [coprime_kv_swarm.py](../../chimera_tp/platform/frontier/coprime_kv_swarm.py#L158), `tests/test_chimera_phoenix_reincarnation.py:39` và `tests/test_kioxia_organ_20261130.py:245` đã xác minh là dữ liệu fixture giả phục vụ unit test bộ lọc PII.
- **Cảnh báo xuống dòng CRLF/LF (`12` tệp):** `chimera_tp/cli.py`, `chimera_tp/platform/substrate.py`, `docs/MOONSHOT_VAULT.md`, `plugins/chimera-cortex/mcp_instructions.md`, `plugins/chimera-cortex/rules/AGENTS.md`, `pyproject.toml`, `scripts/verify_clean_build.py`, `tasks/lessons.md`, `tests/test_chimera.py`, `tests/test_ncm_evolution.py`, `tests/test_omega_spine_mcp_hooks.py`, `tests/test_v24_packaging_repro.py` — chuẩn hóa `.gitattributes` / `core.autocrlf` trước khi commit Lô 1 và Lô 5.

#### Bảng phân lô 5 Commit sạch (`0` chồng lấn, `0` tệp bỏ sót, bisect-safe)

| Thứ tự | Lô Commit | Số tệp | Thành phần chính | Cổng kiểm thử bắt buộc trước khi commit |
|---:|---|---:|---|---|
| **1** | `feat(omega-spine,platform): harden Omega-Spine, Symbiont, Dashboard/Mesh core & workstation organs` | `70` (`34M + 36??`) | Lõi `chimera_tp/omega_spine/*`, `cli.py`, `dashboard.py`, `universe_ui.py`, `substrate.py`, `agent_symbiont.py`, `app_harness.py`, `plugins/chimera-cortex/*`, `docs/MOONSHOT_VAULT.md`, `tasks/lessons.md` và bộ kiểm thử tương ứng | `python -m pytest -q tests/test_chimera.py tests/test_omega_spine_mcp_hooks.py tests/test_ncm_evolution.py tests/test_quota_cliff_defense.py tests/test_sentinel_429_mesh.py tests/test_kioxia_organ_20261130.py` |
| **2** | `feat(genesis): add Protocol v29 Genesis substrate, standalone entrypoint, winprobe builder & tests` | `31` (`0M + 31??`) | `chimera_genesis.py`, toàn bộ `chimera_tp/platform/genesis/*`, `docs/GENESIS_V29.md`, 3 script `verify_genesis*`/`build_genesis_winprobe.py` và 4 tệp test Genesis | `python -m pytest -q tests/test_genesis_anchor.py tests/test_genesis_evolution.py tests/test_genesis_protocol.py tests/test_dashboard_genesis_resilience_20261201.py` |
| **3** | `feat(frontier): add Parts XXXIV-XXXVI Frontier & Transcendence lazy-loaded engines and tests` | `28` (`0M + 28??`) | 24 module `chimera_tp/platform/frontier/*` (Phần XXXIV–XXXVI, nạp trễ) + 4 tệp test `test_frontier_evolution.py`, `test_transcendence_*.py` | `$env:NO_PROXY='127.0.0.1,localhost'; python -m pytest -q tests/test_frontier_evolution.py tests/test_transcendence_level3.py tests/test_transcendence_math.py tests/test_transcendence_systems.py` |
| **4** | `feat(axiom-zero-rc1): add Part XXXVII native C/CUDA sidecars & P0-P2 RC1 security/latency hardening` | `28` (`5M + 23??`) | 20 module AXIOM-ZERO + GPU reservation + `guarded_cas.py` + `nvcuda_ptx.py`, nguồn `native/axiom_numeric/{kernels.c,reactor.cu}`, `axiom_reactor.ptx`, 4 tệp test gồm `test_axiom_hardening.py` | `python -m pytest -q tests/test_axiom_control.py tests/test_axiom_hardening.py tests/test_axiom_storage.py tests/test_cuda_worker.py` |
| **5** | `build(rc1): add AXIOM-ZERO packaging/build/verify scripts, canonical RC1 receipts & promotion reports` | `28` (`3M + 25??`) | `pyproject.toml`, `setup.py`, 10 script build/verify/bench/mutation, `tests/test_v24_packaging_repro.py`, 4 báo cáo `docs/reports/CHIMERA_*` (gồm báo cáo này), và bộ biên nhận RC1 chuẩn (`tasks/axiom_zero_rc1_*_20261203.{json,xml}`, `axiom_zero_autocad_reserved_20261203.json`, `axiom_zero_physical_20261202.json`) | `python -m pytest -q tests/test_v24_packaging_repro.py; python scripts/verify_clean_build.py; python scripts/check_transcendence_mutations.py` |

#### Danh mục loại trừ khỏi Git và dọn rác workspace

| Nhóm tệp | Số lượng | Trạng thái `.gitignore` | Hành động bắt buộc |
|---|---:|---|---|
| **Biên nhận trung gian bị thay thế (`tasks/axiom_zero_*`, `tasks/transcendence_*`, `tasks/frontier_*`)** | `44` | Chưa ignore (hiện đang untracked) | **KHÔNG commit.** Di chuyển ra thư mục lưu trữ ngoài repo (hoặc xóa) trước khi gắn tag RC1 vì đã được thay thế trọn vẹn bởi bộ `tasks/axiom_zero_rc1_*_20261203.{json,xml}`. |
| **Bản sao lưu cấu hình (`*.bak-authority-*`)** | `5` | Đã ignore (`*.bak-authority-*`) | Xóa khỏi gốc repo (`.github/copilot-instructions.md.bak-*`, `AGENTS.md.bak-*`, `GEMINI.md.bak-*`). |
| **Nhị phân sao lưu cũ (`chimera_tp/_chimera_core.dll.prev`)** | `1` | Đã ignore (`*.dll.prev`) | Xóa khỏi `chimera_tp/` và thêm mẫu tổng quát `*.prev` vào `.gitignore`. |
| **Nhật ký sự cố AutoCAD (`ErrorReports/.../cer.log`)** | `1` | Đã ignore (`/ErrorReports/`) | Xóa thư mục `ErrorReports/`. |
| **Kho wheel đã dựng (`dist/`) & bản build tạm (`build/`, `*.egg-info/`)** | `259` (`10` wheel + `243` build + `6` egg-info) | Đã ignore (`dist/`, `build/`, `*.egg-info/`) | Giữ ngoài Git; chỉ phân phối wheel RC1 (`dist/frontier-xxxvii/official-rc1/`) kèm tệp SHA-256 làm hiện vật phát hành. |
| **Nhị phân biên dịch, `/bin/`, `.ruff_cache/`, file soak & HTML cục bộ** | `82` (`14` native + `3` bin + `15` ruff + `2` soak + `48` local) | Đã ignore | Không đưa vào Git; bổ sung thêm **3 quy tắc vào `.gitignore`**: `.ruff_cache/`, `tasks/*.xml`, `*.prev`. |

---

## Phần C — Phương án Đưa lên Chính thức (Official Promotion Plan — 4 Giai đoạn có cổng & hoàn tác)

Toàn bộ lộ trình tuân thủ nghiêm ngặt **Luật 3 (Peer Guard)**, **Luật 6 (Lab → Shadow → Active & Do-No-Harm Rollback)** và **Luật 7 (Trần `80 MiB`, nạp trễ)** của [UNIFICATION_DOCTRINE.md](../UNIFICATION_DOCTRINE.md).

```mermaid
flowchart LR
    G0["Giai doan 0: Chot Git sach & Tai dung tu git archive"] --> G1["Giai doan 1: Chuyen Shadow song song win-desktop + svhome"]
    G1 --> G2["Giai doan 2: Soak 24h & 3+1 Cong Nghiem Thu Bat Buoc"]
    G2 --> G3["Giai doan 3: Thang hang Active Tang A, giu Opt-In Tang B"]
    G1 -. "Loi cong 12s / RSS >= 80 MiB" .-> RB["Hoan tac khan cap < 30s ve trust_shield_42e0e2fca059"]
    G2 -. "Doi PID / P99 xau di / PeerGuard" .-> RB
    G3 -. "Auto-Rollback Luat 6" .-> RB
```

---

### Giai đoạn 0 — Chốt Git sạch, Đóng băng RC1 và Kiểm chứng tái dựng từ `git archive`

**Mục tiêu:** Loại bỏ hoàn toàn trạng thái "working tree bẩn" (229 tệp chưa chốt), khóa mã nguồn bất biến bằng tag cục bộ và chứng minh gói RC1 tái dựng được 100% từ mã nguồn sạch trong Git.

1. **Vệ sinh workspace & chuẩn hóa `.gitignore` / xuống dòng:**
   - Di chuyển `44` biên nhận tạm ra ngoài kho; xóa `5` tệp `*.bak-authority-*`, `chimera_tp/_chimera_core.dll.prev` và `ErrorReports/`.
   - Bổ sung `.ruff_cache/`, `tasks/*.xml`, `*.prev` vào `.gitignore` (dùng `git add -f` riêng cho `tasks/axiom_zero_rc1_regression_20261203.xml` nếu muốn lưu JUnit chuẩn, hoặc lưu SHA-256 trong manifest JSON).
   - Kiểm tra 12 tệp cảnh báo CRLF/LF để diff sạch trên cả Windows và Linux/WSL2.
2. **Commit tuần tự 5 lô sạch (theo bảng B.4) và chạy cổng kiểm thử sau từng lô:**
   - Sau Lô 5, xác nhận `git status --porcelain` trả rỗng hoàn toàn.
   - Gắn tag cục bộ bất biến (chỉ đẩy remote sau khi người vận hành phê duyệt tường minh):
     ```powershell
     git tag -a v18.0.0-axiom-zero-rc1 -m "AXIOM-ZERO RC1 hardened (P0-P2 closed, 25-file regression + WSL2 9/9 PeerGuard)"
     ```
3. **Kiểm chứng tái dựng từ `git archive` trong thư mục sạch ngoài checkout:**
   ```powershell
   $cleanDir = "$env:TEMP\chimera-rc1-archive-verify"
   Remove-Item -Recurse -Force $cleanDir -ErrorAction SilentlyContinue
   New-Item -ItemType Directory -Path $cleanDir | Out-Null
   git archive --format=zip -o "$cleanDir\src.zip" v18.0.0-axiom-zero-rc1
   Expand-Archive -Path "$cleanDir\src.zip" -DestinationPath "$cleanDir\src"
   # Dựng lại sidecar native + PTX và xác minh wheel từ bản sạch:
   python "$cleanDir\src\scripts\build_axiom_numeric.py"
   python "$cleanDir\src\scripts\build_axiom_ptx.py"
   python "$cleanDir\src\scripts\verify_axiom_wheel.py" --tools "$env:TEMP\chimera-axiom-wheel-tools" --pip $pipWheel --hardware --dist "$cleanDir\dist" --result "$cleanDir\win.json" --receipt "$cleanDir\win_pkg.json"
   ```
   Lặp lại `verify_axiom_wheel.py` trên WSL2 (`python3`, bỏ `--hardware`) từ cùng bản trích xuất sạch.

**Tiêu chí Cổng ra Giai đoạn 0 (PASS / FAIL):**
- **PASS:** `git status --porcelain` rỗng; `5/5` lô vượt test cục bộ (exit `0`); bản dựng từ `git archive` trên cả Windows và WSL2 đều có `build_exit=0`, `install_exit=0`, `tests_exit=0`, `fallback_exit=0`, `benchmark_exit=0`, `wx_enabled=false`, `dispatch="native_dll"`, `0` import thiếu.
- **FAIL:** Bất kỳ tệp thiếu nào khi trích `git archive` (bắt sót file chưa `git add`) hoặc lỗi build/test.

---

### Giai đoạn 1 — Chuyển bản Shadow song song lên 2 máy thật (`win-desktop` & `svhome`)

**Mục tiêu:** Đưa đúng bản `axiom_zero_rc1_<shortsha>` lên chạy phục vụ song song ở chế độ **Shadow** (`auto_activated=False` cho toàn bộ động cơ Frontier/AXIOM, nạp trễ theo Luật 7), đồng thời giữ nguyên thư mục **`trust_shield_42e0e2fca059`** đóng băng trên cả hai máy làm đích hoàn tác tức thì.

#### Bước 1.1 — Khắc phục tiền điều kiện bắt buộc trên `svhome` (trước khi hội tụ)

```bash
ssh svhome '
set -euo pipefail
DROPIN="$HOME/.config/systemd/user/chimera-hyper-daemon.service.d"
# 1. Gỡ drop-in zzzzzzzzzz đang ghim cứng WorkingDirectory cũ (ngăn chặn watcher hội tụ):
if [ -f "$DROPIN/zzzzzzzzzz-quota-shield-20261129.conf" ]; then
  mv "$DROPIN/zzzzzzzzzz-quota-shield-20261129.conf" "$DROPIN/99-previous-trust-shield.conf.disabled"
fi
# 2. Bật CHIMERA_COMPACT_INDEX_CACHE=1 (PRAGMA cache_size=-384 = 384 KiB) giữ RSS < 55 MiB & tránh IMMORTAL_MOLT:
printf "[Service]\nEnvironment=CHIMERA_COMPACT_INDEX_CACHE=1\n" > "$DROPIN/98-compact-index.conf"
systemctl --user daemon-reload
ls -la "$DROPIN"
'
```

#### Bước 1.2 — Khắc phục tiền điều kiện bắt buộc trên `win-desktop` (trước khi hội tụ)

```powershell
# Giữ nguyên Logon Mode = Interactive only (Session 1 để Local\ GPU reservation hoạt động trực tiếp!),
# CHỈ gỡ ExecutionTimeLimit=72:00:00 -> PT0S để Task Scheduler không cắt tiến trình giữa soak 24h:
$t = Get-ScheduledTask -TaskName 'ChimeraHyperDashboard'
$s = $t.Settings
$s.ExecutionTimeLimit = 'PT0S'
Set-ScheduledTask -TaskName 'ChimeraHyperDashboard' -Settings $s | Out-Null
schtasks /query /tn "\ChimeraHyperDashboard" /v /fo LIST | Select-String "Logon Mode|Run As User|Execution|Start In"
```

#### Bước 1.3 — Chuẩn bị thư mục epoch bất biến từ hai wheel RC1 đã xác minh SHA-256

Vì [release_conductor.py](../../chimera_tp/omega_spine/release_conductor.py#L267-L286) không chép `_axiom_numeric.so` và `chimera_genesis.py` qua luồng `pack_release_payload`, cách chuẩn hóa an toàn nhất cho RC1 là giải nén trực tiếp 2 wheel đã xác minh SHA-256 vào thư mục epoch mới `axiom_zero_rc1_<shortsha>` (giữ nguyên thư mục `trust_shield_42e0e2fca059` bên cạnh), chép `bin/chimera-hook*` từ release cũ nếu cần, chạy kiểm tra biên dịch `.pyc` + import biệt lập **trước khi chạm vào daemon đang chạy**:

- **Trên `win-desktop`:**
  1. Xác minh SHA-256 `chimera_tp-18.0.0-py3-none-win_amd64.whl` == `673a00b0e7a665d3d70f367f581335aa6b373034793f5d35ad39ede55691d752`.
  2. Giải nén `chimera_tp/` và `chimera_genesis.py` vào `C:\Users\Admin\AppData\Local\chimera\releases\<EPOCH>` (đảm bảo có đủ `_chimera_core.dll`, `_axiom_numeric.dll`, `axiom_reactor.ptx`, `chimera_genesis.py` và chép `bin\chimera-hook.exe` từ `trust_shield_42e0e2fca059`).
  3. Chạy `python -m compileall -q C:\Users\Admin\AppData\Local\chimera\releases\<EPOCH>\chimera_tp` và kiểm chứng nạp lạnh bằng `python -I -c "import sys; sys.path.insert(0, r'C:\Users\Admin\AppData\Local\chimera\releases\<EPOCH>'); import chimera_tp.omega_spine.streamable_mcp, chimera_tp.platform.frontier.silicon_forge as sf; print(sf.capabilities())"` (bắt buộc `native=True, dispatch='native_dll', wx_enabled=False`).
  4. Ghi nguyên tử `C:\Users\Admin\AppData\Local\chimera\releases\DESIRED_RELEASE.json` với `"epoch": "<EPOCH>"`, `"rollback_epoch": "trust_shield_42e0e2fca059"`.
  5. Chạy dry-run rồi hội tụ bằng watcher chính chủ:
     ```powershell
     python scripts/chimera_release_watcher.py --converge --dry-run --releases-root "C:\Users\Admin\AppData\Local\chimera\releases" --anchor-url http://127.0.0.1:9780
     python scripts/chimera_release_watcher.py --converge --releases-root "C:\Users\Admin\AppData\Local\chimera\releases" --anchor-url http://127.0.0.1:9780
     ```
- **Trên `svhome`:**
  1. Chuyển `chimera_tp-18.0.0-py3-none-linux_x86_64.whl` qua `scp` và xác minh SHA-256 trên `svhome` == `2218abed51f95e2a170de038af9ffab1d7cac7bd995728a9f6699c2a293f0233`.
  2. Giải nén `chimera_tp/` và `chimera_genesis.py` vào `/home/svhome/.local/share/chimera/releases/<EPOCH>` (đảm bảo đủ `_chimera_core.so`, `_axiom_numeric.so`, `axiom_reactor.ptx`, `chimera_genesis.py` và bảo toàn `bin/chimera-hook` từ `trust_shield_42e0e2fca059`).
  3. Chạy `python3 -m compileall -q /home/svhome/.local/share/chimera/releases/<EPOCH>/chimera_tp` (đạt 100% `.pyc` cho Python `3.14.4` nhằm tránh tăng RSS khi biên dịch lúc chạy) và kiểm chứng nạp biệt lập `python3 -I` (`_axiom_numeric.so` nạp sạch trên glibc của `svhome` với `avx2=True, avx512f_bw=False, gfni=False, wx_enabled=False`).
  4. Ghi nguyên tử `/home/svhome/.local/share/chimera/releases/DESIRED_RELEASE.json` với `"epoch": "<EPOCH>"`, `"rollback_epoch": "trust_shield_42e0e2fca059"` — đơn vị `chimera-release-watcher.path` tự kích hoạt `chimera_release_watcher.py --converge`, cập nhật `zz-workstation-active-release.conf`, khởi động lại `chimera-hyper-daemon.service`, kiểm tra `/.well-known/chimera.json` + `POST /mcp tools/list` trong `12,0 s` (tự hoàn tác trong `10,0 s` nếu hỏng) và ghi `RELEASE_RECEIPT.json`.

#### Bước 1.4 — Kiểm tra hậu hội tụ (T+0) và tạo biên nhận rollout

1. Kiểm chứng đồng nhất mã nguồn hai nút:
   ```powershell
   python scripts/verify_node_source_parity.py --peer svhome --out tasks/node_source_parity_<EPOCH>.json
   ```
2. Xác minh ngay 5 bất biến trên cả 2 nút:
   - `/.well-known/chimera.json` trả `runtime_source_dir` chứa `<EPOCH>`, `version == "18.0.0"`, `zero_weight.zero_weight_ok == true`.
   - `POST /mcp` (`tools/list`) trả đúng **`6`** MCP Eager Super-Tools.
   - `win-desktop`: `ProcessIdToSessionId(NEW_WIN_PID) == 1` (`same_session: true`) và RSS `< 60 MiB`.
   - `svhome`: `/proc/<NEW_LINUX_PID>/environ` có `CHIMERA_COMPACT_INDEX_CACHE=1`, `VmRSS < 55 MiB`, `VmHWM < 65 MiB`, không lỗi journald.
   - Ghi biên nhận rollout chuẩn `tasks/workstation_rollout_<EPOCH>.json` (schema `chimera.workstation-rollout/1` chứa `release`, `nodes.{win-desktop,svhome}.{pid,started_at}`, `live.{win-desktop,svhome}.version`) để cấp đầu vào cho Giai đoạn 2.

---

### Giai đoạn 2 — Cửa sổ Soak 24 giờ & Các Cổng Nghiệm Thu Bắt Buộc

Không được phép bật bất kỳ động cơ mới nào sang `Active` trước khi **cả 3 cổng bắt buộc** (và Cổng 4 nếu kích hoạt lưu trữ vật lý từ xa) đạt `PASS` với biên nhận có chữ ký SHA-256.

| Cổng | Phạm vi kiểm định | Lệnh chạy thực tế (đã xác minh từ mã nguồn) | Tiêu chí PASS định lượng | Tiêu chí FAIL (dừng / hoàn tác) |
|---|---|---|---|---|
| **Cổng 1 — Soak RAM 24 giờ hai nút** | Ổn định tiến trình, chống rò RAM, chống `IMMORTAL_MOLT`, toàn vẹn nguồn hàng giờ | `python scripts/monitor_daemon_budget.py --out tasks/live_daemon_soak_<EPOCH>.json --release <EPOCH> --rollout tasks/workstation_rollout_<EPOCH>.json --windows-pid <WIN_PID> --linux-pid <LINUX_PID> --interval 120`<br>`python scripts/check_daemon_soak.py tasks/live_daemon_soak_<EPOCH>.json --rollout tasks/workstation_rollout_<EPOCH>.json` | `check_daemon_soak.py` thoát **exit `0`** (`state == "passed"`): đủ `>= 86.400 s`; **`0`** lần đổi PID hoặc `started_at` trên cả `win-desktop` và `svhome`; đỉnh kernel `< 80,0 MiB` (`83.886.080 B`) trên cả 2 nút; **`svhome` RSS `< 60 MiB` (mục tiêu `< 55,0 MiB`, `at_or_above_target == 0` sau khi bật `CHIMERA_COMPACT_INDEX_CACHE=1`)**; kiểm tra SHA-256 nguồn hàng giờ (`3600 s`) + cuối kỳ đạt 100%; không có khoảng trống quan trắc `> 260 s`. | Exit `2`, bất kỳ lần tự khởi động lại/`IMMORTAL_MOLT`/đổi PID nào, peak `>= 80 MiB`, hoặc sai lệch SHA-256 nguồn. |
| **Cổng 2 — AutoCAD 2027 tương tác (`10/10` cặp `PresentMon P99`)** | Bảo vệ khung hình cửa sổ `acad.exe` thật & khóa nhường GPU | *Tiền điều kiện:* cài PresentMon 2.6.x x64.<br>`node scripts/measure_cad_build.mjs preflight --presentmon <PM_EXE> --out tasks/cad_rc1_preflight`<br>`node scripts/measure_cad_build.mjs peer-preflight --service-p95-ms <LIMIT_MS> --out tasks/cad_rc1_peer`<br>`node scripts/measure_cad_build.mjs run --service-p95-ms <LIMIT_MS> --pairs 10 --seconds 30 --presentmon <PM_EXE> --dwg "C:\Program Files\Autodesk\AutoCAD 2027\Sample\Database Connectivity\Floor Plan Sample.dwg" --out tasks/cad_rc1_10pair`<br>Kết hợp `python scripts/bench_axiom_autocad.py --exe "C:\Program Files\Autodesk\AutoCAD 2027\accoreconsole.exe" --drawing "...\Floor Plan Sample.dwg" --regens 48 --reserve --out tasks/axiom_zero_autocad_rc1.json`. | Đủ **`10/10`** cặp AB/BA hợp lệ (`>= 100` khoảng hiển thị/nhánh, `display_coverage` trong `0,70..1,05`, `>= 20` probe dịch vụ/nhánh, `0` lỗi probe); **P99 khung hình `acad.exe` không xấu hơn baseline** (và đạt giảm `>= 20%` P99 với tăng thời gian job `<= 10%` nếu bật offload); **`0` khung khựng `> 50 ms`** do worker GPU gây ra; `0` lô GPU chạy đè trong khoảng giữ quyền; `worst_service_p95_ms <= service_budget_ms`; `0` vi phạm cầu chì `peer_guard`. | Thiếu cặp hợp lệ, xuất hiện khựng `> 50 ms` do tải GPU nền, P99 xấu đi so với baseline, hoặc làm vỡ P95 dịch vụ `svhome`. |
| **Cổng 3 — Hiệu chỉnh CBF & Kiểm định Holdout Conformal Shield trên telemetry `svhome` thật 24h+** | Loại bỏ giả định mô phỏng tổng hợp trước khi bật quyết định thật | Trích xuất chuỗi telemetry 24h+ thật từ `svhome` (`coretemp.Package id 0`, `MemAvailable`, `load1`, P95 `Radar`/`Tqouta`, luồng quota thật); hiệu chỉnh biên nhiễu mô hình sai phân CBF ở phân vị 99% thực đo; chạy đánh giá holdout độc lập cho `conformal_shield` trên từng luồng riêng (nhiệt, quota, nhãn tự nhận). | **CBF:** `0` mẫu vượt ngưỡng an toàn (`< 70 °C`, `>= 2,5 GiB`, `load1 <= 1,8`), `govern()` dưới ngân sách độ trễ kể cả ca 4D, kích hoạt đúng `safe_fallback_control=[0.0]*n` ở bài kiểm thử `h < 0`. **ACI:** bao phủ thực nghiệm trên tập holdout độc lập đạt **`>= 93%`** (đích `95%`), tỷ lệ lỗi tự nhận giảm rõ rệt so với baseline không ngưỡng tin cậy, tỷ lệ chuyển duyệt nằm trong giới hạn vận hành và không nổ khoảng vô biên. | CBF để lọt vi phạm biên trên chuỗi thực; ACI lệch bao phủ nghiêm trọng hoặc bão hòa chuyển duyệt (`> 50%` ca thường) trên tập holdout thật. |
| **Cổng 4 *(Có điều kiện)* — Diễn tập vật lý `ColdVault` & `Colab`** | Chỉ bắt buộc nếu kích hoạt ORAM/LRC sang đĩa ngoài `F:/` hoặc Colab | Gắn `F:/ChimeraColdVault`: chạy phiên ghi/ngắt tiến trình đột ngột/mở lại `DurableORAM` (kiểm chứng WAL + DPAPI + băng thông đĩa thật). Chạy 1 tác vụ `colab_cli_bridge` có khai báo ngân sách CU (từ số dư `348,92 CU`) và 1 lượt diễn tập rút 1 mảnh/nút vật lý `lrc_diamond` kèm đối chiếu SHA-256 độc lập của payload khôi phục. | Phục hồi nguyên vẹn 100% payload sau ngắt nguồn/mất nút, không rò plaintext trên kênh/đĩa server, chi phí CU khớp ngân sách khai báo, RAM bản đồ client nằm trong giới hạn. | Mất dữ liệu sau ngắt đột ngột, sai SHA-256 khôi phục, vượt ngân sách CU. *(Nếu chưa gắn `F:/`, bỏ qua Cổng 4 nhưng bắt buộc giữ `lrc_diamond` ở Tầng B và giới hạn `oram_store` ở kho bí mật cục bộ nhỏ.)* |

---

### Giai đoạn 3 — Thăng hạng `Active` chọn lọc theo Luật 7 `UNIFICATION_DOCTRINE.md`

Theo **Luật 7 (Hợp nhất ngược & Trần `80 MiB`)**, KHÔNG BAO GIỜ kích hoạt đại trà toàn bộ `42` hệ thống con Frontier vào tiến trình thường trú. Chỉ các cơ chế hạ tầng bảo vệ/tăng tốc đã có bằng chứng định lượng vượt Cổng 1–3 mới được lên **Tầng A (`Active`)**; toàn bộ động cơ nghiên cứu/chuyên dụng giữ ở **Tầng B (`Opt-In / Lazy-Loaded`, `auto_activated=False`)**.

#### Ma trận phân tầng thăng hạng chính thức

| Phân tầng | Module / Năng lực | Điều kiện kích hoạt | Chính sách vận hành chính thức |
|---|---|---|---|
| **Tầng A — Lên `Active` chính thức** *(sau khi đạt Giai đoạn 2)* | **`gpu_reservation` + `nvcuda_ptx` unified yield** | Đạt Cổng 1 + Cổng 2 (giữ Session 1 trên `win-desktop`) | Bật mặc định để bảo vệ `acad.exe`/`accoreconsole.exe` trước mọi worker GPU (`reactor_worker`, `NvCudaPtxEngine`, `LiveDp4aPtxEngine`, `CudaWorkerEngine`). |
| **Tầng A — Lên `Active` chính thức** | **`guarded_cas` hardlink-safe** (`_canonical_path_matches`) | Đạt Cổng 1 | Bật mặc định cho đường phân phối/xác thực hiện vật build và CAS đa luồng trên Windows NTFS và Linux. |
| **Tầng A — Lên `Active` chính thức** | **`silicon_forge` chế độ direct native DLL/SO** | Đạt Cổng 1 (`wx_enabled=False` cố định) | Bật mặc định nhánh gọi trực tiếp `_axiom_numeric.{dll,so}` (`dispatch="native_dll"`, **`0` trang W→RX**). Cấm bật `use_wx=True` trong cấu hình vận hành mặc định. |
| **Tầng A — Lên `Active` chính thức** | **`cbf_governor`** (dual active-set QP + `safe_fallback_control`) | Đạt Cổng 1 + Cổng 3 (đã hiệu chỉnh biên nhiễu từ telemetry `svhome` thật) | Hoạt động ở tầng điều tiết tải mềm phía sau cầu chì cứng `peer_guard` (không bao giờ được nới lỏng giới hạn Luật 3). Khi `h < 0` hoặc `infeasible`, trả ngay `safe_fallback_control=[0.0]*n`. |
| **Tầng A — Lên `Active` chính thức** | **`conformal_shield` (ACI)** | Đạt Cổng 1 + Cổng 3 (đạt bao phủ holdout thật) | Bật mặc định để giám sát khoảng tin cậy nhiệt/quota và ngưỡng chuyển duyệt có kiểm soát rủi ro. |
| **Tầng A — Lên `Active` chính thức *(phạm vi có giới hạn)*** | **`oram_store` (SQLite WAL + Windows DPAPI)** | Đạt Cổng 1 (bổ sung Cổng 4 nếu nối tới `F:/ChimeraColdVault`) | Bật cho **kho bí mật / metadata kích thước nhỏ–trung bình (`N <= 4096`)**, bắt buộc dùng phiên ngữ cảnh `with DurableORAM(...) as store:` để giữ độ trễ `~1,3 ms` và tránh rò tay cầm tệp. |
| **Tầng B — Giữ `Opt-In / Lazy-Loaded`** *(`auto_activated=False`, CẤM bật Active đại trà)* | **7 động cơ Phần XXXIV + `functor_os`:** `sheaf_cohomology`, `wasserstein_fluid`, `noether_invariant`, `padic_cortex`, `propagator_mind`, `maxwell_demon`, `godel_engine`, `functor_os` | Chỉ nạp khi gọi tường minh API Frontier | Nạp trễ (`0` byte lúc khởi động daemon). Riêng **`godel_engine` bắt buộc giữ chế độ chỉ đề xuất (`review-only`)**, chỉ áp bản vá tối ưu sau khi người vận hành phê duyệt tường minh. |
| **Tầng B — Giữ `Opt-In / Lazy-Loaded`** *(`auto_activated=False`)* | **Động cơ kiểm chứng & mật mã đặc thù:** `session_pi`, `vdf_chronos`, `lrc_diamond`, `concolic_prover` | Chỉ gọi theo yêu cầu/hợp đồng cụ thể | `session_pi` cho kiểm chứng giao thức hữu hạn khai báo; `vdf_chronos` cho tác vụ cần bằng chứng tuần tự (chỉ dùng phân công đa nút sau diễn tập cam kết seed riêng); `lrc_diamond` chỉ kích hoạt lưu trữ phân tán khi vượt Cổng 4; `concolic_prover` chỉ chạy khi lệnh ghi cung cấp hợp đồng số học tường minh. |
| **Tầng B — Điều phối theo ngưỡng lô thực chứng** *(`auto_activated=False`)* | **`ptx_reactor` / `reactor.cu` (GPU) & `wildcard_ntt`** | Chỉ chuyển thiết bị khi kích thước lô vượt ngưỡng thắng `cpu_native` / `python_re` | **CẤM đẩy NTT/GEMM cỡ nhỏ lên GPU** (`cpu_native` nhanh hơn GPU `4,05×` ở NTT `24×128`; CPU nhanh hơn ở GEMM `24×64×20`). Chỉ gọi GPU cho lô đủ lớn hoặc bài toán đã chứng minh thắng (như Ray–BVH `4,59×`). Chỉ dùng Wildcard NTT thay `python_re` cho mẫu dài dày wildcard (`m >= 256`, mật độ `?` cao). |

---

### Runbook Hoàn tác khẩn cấp (`< 30 giây`) & Tự động hoàn tác (Auto-Rollback Trigger — Luật 6)

#### 1. Bảng ngưỡng kích hoạt Auto-Rollback (Luật 6 — Do-No-Harm)

| Tín hiệu giám sát | Ngưỡng kích hoạt | Cơ chế phản ứng |
|---|---|---|
| **Hội tụ release mới thất bại** | Sau khi restart, trong `12,0 s` không có `/.well-known/chimera.json` khớp `<EPOCH>` hoặc `POST /mcp tools/list < 6` tool | **Tự động (có sẵn):** [chimera_release_watcher.py](../../scripts/chimera_release_watcher.py#L106-L108) tự động chuyển ngược về `rollback_epoch = trust_shield_42e0e2fca059` và xác minh lại trong `<= 10,0 s`. |
| **Trần RAM Luật 7 / `IMMORTAL_MOLT`** | `win-desktop` hoặc `svhome` chạm đỉnh `>= 80 MiB`, hoặc `svhome` có RSS duy trì `>= 76 MiB` / phát sinh đổi PID ngoài kế hoạch | **Khẩn cấp (< 30 s):** Dừng thử nghiệm Shadow/Active, hoàn tác về `trust_shield_42e0e2fca059`, thu log `journalctl` / `live_daemon_soak_*.json` và khóa chính sách khỏi danh sách tự động. |
| **Ảnh hưởng AutoCAD / giao diện người dùng** | `acad.exe` phát sinh khựng `> 50 ms` liên kết tải GPU nền, P99 khung hình xấu hơn baseline, hoặc mất đồng nhất Session 1 trên `win-desktop` | **Khẩn cấp (< 30 s):** Nhả toàn bộ lease CUDA, tắt cờ Active của nhánh GPU/offload, hoàn tác `win-desktop` về `trust_shield_42e0e2fca059`. |
| **Cầu chì nút yếu `svhome` (Luật 3)** | `coretemp.Package id 0 >= 70 °C`, `MemAvailable < 2,5 GiB`, `load1 > 1,8`, đĩa trống `< 15 GB`, hoặc P95 `Radar`/`Tqouta` vượt ngưỡng | **Tự động + Khẩn cấp:** `peer_guard` lập tức từ chối nhận job khách; nếu nguyên nhân do daemon mới, hoàn tác `svhome` về `trust_shield_42e0e2fca059` trong `< 30 s`. |
| **Vi phạm bất biến an toàn** | Phát hiện `wx_enabled == True` ngoài ý muốn, `imported_at_boot` khác rỗng, hoặc lệch SHA-256 mã nguồn trong kiểm tra hàng giờ | **Khẩn cấp (< 30 s):** Hoàn tác ngay hai nút về `trust_shield_42e0e2fca059` và cô lập hiện vật để điều tra. |

#### 2. Lệnh hoàn tác khẩn cấp tức thì về `trust_shield_42e0e2fca059` (`< 30 giây`)

- **Nút `win-desktop` (thời gian hoàn tác dự kiến `5–15 giây`):**
  ```powershell
  $root = "C:\Users\Admin\AppData\Local\chimera\releases"
  $manifest = @{
      schema = "chimera.desired_release.v1"
      epoch = "trust_shield_42e0e2fca059"
      rollback_epoch = ""
      requested_at = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
      health_endpoints = @("/.well-known/chimera.json", "/mcp")
  } | ConvertTo-Json -Depth 4
  $tmp = Join-Path $root ".DESIRED_RELEASE.rollback.tmp"
  Set-Content -Path $tmp -Value $manifest -Encoding UTF8
  Move-Item -Force $tmp (Join-Path $root "DESIRED_RELEASE.json")
  python scripts/chimera_release_watcher.py --converge --releases-root $root --anchor-url http://127.0.0.1:9780
  ```
  *(Nhánh dự phòng nếu trước đó sử dụng cơ chế vá tệp tại chỗ `ReleasePromoteEngine` trên `V:\releases\rollback_<rel_epoch_id>`):*
  ```powershell
  Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:9780/v1/agent/release-promote" -ContentType "application/json" -Body '{"action":"rollback","epoch_id":"<rel_epoch_id>","rollback_dir":"V:/releases/rollback_<rel_epoch_id>"}'
  ```

- **Nút `svhome` (thời gian hoàn tác dự kiến `5–15 giây`):**
  ```bash
  # Cách A (Chuẩn — đi qua chimera-release-watcher.path / DESIRED_RELEASE.json):
  ssh svhome '
  set -euo pipefail
  ROOT="$HOME/.local/share/chimera/releases"
  cat > "$ROOT/.DESIRED_RELEASE.rb.tmp" <<EOF
  {
    "schema": "chimera.desired_release.v1",
    "epoch": "trust_shield_42e0e2fca059",
    "rollback_epoch": "",
    "health_endpoints": ["/.well-known/chimera.json", "/mcp"]
  }
  EOF
  mv -f "$ROOT/.DESIRED_RELEASE.rb.tmp" "$ROOT/DESIRED_RELEASE.json"
  '

  # Cách B (Trực tiếp qua systemd — dùng ngay nếu watcher bị kẹt):
  ssh svhome '
  set -euo pipefail
  DROPIN="$HOME/.config/systemd/user/chimera-hyper-daemon.service.d/zz-workstation-active-release.conf"
  printf "[Service]\nWorkingDirectory=/home/svhome/.local/share/chimera/releases/trust_shield_42e0e2fca059\n" > "$DROPIN"
  systemctl --user daemon-reload
  systemctl --user restart chimera-hyper-daemon.service
  '
  ```

#### 3. Kiểm chứng sau hoàn tác (T+15 giây — bắt buộc ghi nhận)

```powershell
# Xác minh win-desktop (chạy cục bộ) và svhome (qua Tailscale):
foreach ($url in @("http://127.0.0.1:9780", "http://100.116.112.22:9780")) {
    $wk = Invoke-RestMethod "$url/.well-known/chimera.json" -TimeoutSec 4
    $mcp = Invoke-RestMethod -Method Post -Uri "$url/mcp" -ContentType "application/json" -Body '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}' -TimeoutSec 4
    [pscustomobject]@{
        node = $wk.node_name
        pid = $wk.pid
        release = Split-Path $wk.runtime_source_dir -Leaf
        rss_mib = $wk.zero_weight.daemon_ram_mb
        mcp_tools = $mcp.result.tools.Count
    }
}
```

**Đạt chuẩn hoàn tác khi:** Cả 2 nút trả `release == "trust_shield_42e0e2fca059"`, `mcp_tools == 6`, `rss_mib < 60`, và chính sách gây sự cố đã được ghi nhận vào `tasks/lessons.md` cũng như khóa khỏi danh sách tự kích hoạt theo Luật 6.
